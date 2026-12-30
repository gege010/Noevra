"""Researcher: search from every lane, then open the most promising sources."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date
import json
import math

import structlog

from src.agents.calls import ResearchError, ask_json
from src.agents.capacity import Capacity, capacity, simple, source_limit, time_for_more
from src.agents.contracts import Selection
from src.agents.evidence import UNTRUSTED_DATA, dated, has_text
from src.agents.llm_factory import create_llm
from src.agents.origins import (
    is_review,
    landmarks,
    leads,
    relate,
    trace_originals,
    without_retracted,
)
from src.agents.reading import portions, read_page, terms, untitled
from src.agents.state import AgentState
from src.services import document_service
from src.agents.tools import (
    SearchUnavailable,
    arxiv_search,
    crossref_search,
    europepmc_search,
    extract_pages,
    open_full_texts,
    openalex_search,
    pubmed_search,
    tavily_search,
)

logger = structlog.get_logger()

ENOUGH = 4
ENGINE_NAMES = {
    "openalex": "OpenAlex",
    "crossref": "Crossref",
    "pubmed": "PubMed",
    "europepmc": "Europe PMC",
    "arxiv": "arXiv",
    "web": "Web search",
}


def words(text: str) -> set[str]:
    return terms(text.replace("-", " "))


def subject_of(plan: list[dict]) -> set[str]:
    """The words most planned searches share: what the question is about, not how it is studied."""
    counts = Counter(w for task in plan for w in words(task.get("search_query") or ""))
    most = {word for word, count in counts.items() if count > 1 and count * 2 > len(plan)}
    if most or len(plan) < 2:
        return most
    # Searches that name their subject in many ways share no word. The commonest ones stand in.
    top = max(counts.values(), default=0)
    return {word for word, count in counts.items() if count > 1 and count * 2 >= top}


def on_subject(source: dict, subject: set[str]) -> bool:
    text = f"{source.get('title', '')} {source.get('snippet', '')}"
    return len(subject & words(text)) >= min(len(subject) // 2 + 1, 3) if subject else True


def weighed(
    lists: list[tuple[dict, list[dict], float]], subject: set[str], cited: Counter | dict
) -> list[tuple[dict, dict]]:
    """Results of every search in one order: what several searches or reviews point to first.

    The model reads only the start of this list, so the order decides what it can choose. The
    first results of each search still come early, so no direction of the plan is crowded out.
    A paper's total citations do not count: they favour old and famous work over direct work.
    """
    first: dict[str, tuple[dict, dict]] = {}
    score: Counter = Counter()
    for task, rows, weight in lists:
        for place, source in enumerate(rows):
            key = source.get("title", "").casefold().strip(" .") or source.get("url", "")
            first.setdefault(key, (task, source))
            score[key] += weight * 20 / (20 + place)
    for key, (task, source) in first.items():
        text = f"{source.get('title', '')} {source.get('snippet', '')}"
        score[key] += 0.6 * math.log2(1 + cited.get((source.get("doi") or "").casefold(), 0))
        if subject:
            score[key] -= 1 - min(1, 2 * len(subject & words(text)) / len(subject))
        if not has_text(source):
            score[key] -= 9
        asked = terms(task.get("search_query", ""))
        if asked and not asked & terms(text):
            score[key] -= 3
    return [first[key] for key, _ in score.most_common()]


def trouble_note(trouble: dict[str, int], answered: dict[str, int]) -> str:
    """Say which index did not answer, so a thin corpus is never read as thin literature."""
    if not trouble:
        return ""
    names = [ENGINE_NAMES[engine] for engine in trouble]
    who = " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
    others = [
        ENGINE_NAMES[engine]
        for engine in ENGINE_NAMES
        if answered.get(engine) and engine not in trouble
    ]
    note = f" {who} did not answer every search"
    return note + (f"; {' and '.join(others)} filled in." if others else ".")


def searches_for(state: AgentState) -> list[dict]:
    """The plan first; afterwards only searches aimed at what is still missing."""
    if not state.get("current_iteration", 0):
        return list(state.get("plan", []))
    if state.get("follow_ups"):
        return list(state["follow_ups"])
    gap = state.get("gap_analysis")
    return (
        [
            {
                "lane": "independent",
                "title": "Gap named by the reviewer",
                "search_query": " ".join(gap.split()[:12]),
                "target_engine": "openalex",
            }
        ]
        if gap
        else []
    )


def readable_urls(source: dict) -> list[str]:
    """The addresses that may hold readable full text, most readable first."""
    if source.get("source_type") == "arxiv" and source.get("arxiv_id"):
        name = source["arxiv_id"]
        return [f"https://arxiv.org/html/{name}", f"https://arxiv.org/pdf/{name}"]
    own = source.get("url") if source.get("source_type") == "web" else ""
    found = [source.get("open_url") or own, source.get("pdf_url")]
    return [url for url in dict.fromkeys(found) if url]


def own_documents(state: AgentState) -> list[dict]:
    """The person's own files as source records, ahead of anything a search finds."""
    texts = [document_service.load(name) for name in state.get("documents") or []]
    return [document_service.as_source(document) for document in texts if document]


async def read_sources(sources: list[dict], question: str, limit: int, room: Capacity) -> int:
    """Attach question-relevant excerpts from full text; the abstract always stays."""
    wanted = terms(question)
    semaphore = asyncio.Semaphore(6)

    def attach(source: dict, text: str) -> bool:
        if len(text) < 1500:
            return False
        source["excerpts"] = portions(text, wanted | terms(source.get("title", "")), room.kept_text)
        source["read"] = "full text"
        return True

    async def read(source: dict) -> bool:
        async with semaphore:
            for url in readable_urls(source):
                # Some results carry no title, or a file name for one. The document has its own.
                details = {} if untitled(source.get("title", "")) else None
                extra = {} if details is None else {"details": details}
                if attach(source, await read_page(url, **extra)):
                    if details and details.get("title"):
                        source["title"] = details["title"]
                    return True
            return False

    for source in sources:
        document = document_service.load(source.get("document_id") or "")
        if document:
            focus = wanted | terms(source["title"])
            source["excerpts"] = portions(document["text"], focus, room.kept_text)
    opened = 0
    # A public archive hands out whole papers with their tables, which pages often withhold.
    filed = [s for s in sources if s.get("doi") and not s.get("excerpts")]
    texts = await open_full_texts([source["doi"] for source in filed]) if filed else {}
    for source in filed:
        if opened < limit:
            opened += attach(source, texts.get(source["doi"].casefold(), ""))
    pages = [source for source in sources if readable_urls(source) and not source.get("excerpts")]
    while pages and opened < limit:
        # Pages that refuse to open make room for the next ones.
        batch, pages = pages[: limit - opened], pages[limit - opened :]
        opened += sum(await asyncio.gather(*(read(source) for source in batch)))
        shut = {
            source["url"]: source
            for source in batch
            if source.get("source_type") == "web" and not source.get("excerpts")
        }
        texts = await extract_pages(list(shut))
        opened += sum(attach(source, texts.get(url, "")) for url, source in shut.items())
    return opened


CHOICE_SYSTEM = """You choose which papers a researcher should read, from what a search returned.

Judge each by its title and abstract:
- Directness first: the same population, exposure, comparison and outcome as the question. Leave out animal, laboratory or neighbouring-topic work unless the question is about it.
- Then strength: for effects, systematic reviews and large or long controlled studies above small or short ones; for facts, original data and official documents.
- Keep the pivotal original studies as well as the reviews that pool them, and the best work that disagrees or finds nothing.
- For rules, dates, prices, products and events: the official text or the body responsible first, then established news organisations, and the most recent of either. Commercial blogs and sellers' pages only when nothing better covers the point.
- Prefer current work where it replaces older work. Of near-duplicates, keep one.
Leaving out weak or off-topic papers is better than filling the list.

For those you leave out, say why, by number: "off_topic" when it does not bear on the question, "weaker" when chosen work answers the same point with a stronger design, "repeats" when it repeats a chosen source, "outdated" when newer work replaces it, "no_room" when it was worth reading but the limit was reached."""

# The only reasons shown to a reader. Anything else a model writes is not a reason.
LEFT_OUT = ("off_topic", "weaker", "repeats", "outdated", "no_room")


async def choose(
    state: AgentState,
    found: list[tuple[dict, dict]],
    limit: int,
    held: list[dict] | tuple = (),
    left: list[dict] | None = None,
) -> list:
    """Let the model pick what to read. Without an answer the ranking by words stands.

    What was passed over is added to `left` with its reason, or none when none was given.
    """
    room = capacity(state)

    def passed_over(kept: list, reasons: dict[int, str]) -> list:
        taken = {id(source) for _, source in kept}
        if left is not None:
            left.extend(
                {
                    "title": source.get("title", "")[:200],
                    "url": source.get("url", ""),
                    "why": reasons.get(n, "") if n <= len(offered) else "not_weighed",
                }
                for n, (_, source) in enumerate(found, 1)
                if id(source) not in taken
            )
        return kept

    offered = found[: room.offered]
    rows = [
        {
            "n": n,
            "title": source.get("title", "")[:250],
            "date": dated(source),
            "where": source.get("journal") or source.get("source_type", ""),
            "cited_by": source.get("citation_count"),
            "abstract": (source.get("snippet") or "")[: room.offered_text],
        }
        for n, (_, source) in enumerate(offered, 1)
    ]
    questions = (state.get("contract") or {}).get("must_resolve") or []
    try:
        answer = await ask_json(
            create_llm,
            state,
            CHOICE_SYSTEM + UNTRUSTED_DATA,
            f"""Question: {state["query"]}
Sub-questions: {json.dumps(questions, ensure_ascii=False)}
Today: {date.today().isoformat()}
{f"The researcher asked: {state['guidance']}" if state.get("guidance") else ""}
{f"Already chosen: {json.dumps([s.get('title', '')[:160] for s in held], ensure_ascii=False)}. The list below is what these papers cite and what cites them. Choose only work that adds something: a pivotal original study, a newer or larger one, or one that disagrees." if held else ""}

Papers and pages:
{json.dumps(rows, ensure_ascii=False)}

Choose at most {limit}, most useful first. Return only this JSON:
{{"keep": [3, 1], "left": {{"off_topic": [2], "weaker": [4]}}}}""",
            Selection,
        )
    except ResearchError:
        raise
    except Exception as exc:
        logger.warning("choice_failed", error_type=type(exc).__name__)
        return passed_over(found[:limit], {})
    kept = [offered[n - 1] for n in dict.fromkeys(answer.keep) if 0 < n <= len(offered)]
    # A later round may find nothing worth adding, but the first needs something to read.
    kept = kept[:limit] or ([] if state.get("sources") or held else found[:limit])
    return passed_over(kept, {n: why for why in LEFT_OUT for n in answer.left.get(why, [])})


async def researcher_node(state: AgentState) -> dict:
    existing = list(state.get("sources", []))
    seen_urls = {s.get("url") for s in existing if s.get("url")}
    seen_dois = {s["doi"].casefold() for s in existing if s.get("doi")}
    seen_titles = {s["title"].casefold().strip() for s in existing if s.get("title")}
    depth = state.get("depth", "standard")
    room = capacity(state)
    per_search = room.per_search.get(depth, 6)
    limit, brief = source_limit(state), simple(state)
    first_round = not state.get("current_iteration", 0)
    own = own_documents(state) if first_round else []
    seen_dois |= {source["doi"].casefold() for source in own if source["doi"]}
    seen_titles |= {source["title"].casefold().strip() for source in own}
    # Keep room to act on what the first round fails to settle.
    may_return = state.get("max_iterations", 1) > 1 and depth != "quick" and not brief
    chasing = first_round and may_return and limit >= 10
    # Part of that room goes to the reference lists of what the searches found.
    budget = round(limit * 0.6) if chasing else limit
    chased_room = round(limit * 0.2) if chasing and state.get("include_academic", True) else 0

    engines = {
        "openalex": openalex_search,
        "crossref": crossref_search,
        "pubmed": pubmed_search,
        "europepmc": europepmc_search,
        "arxiv": arxiv_search,
        "web": tavily_search,
    }
    academic, web = state.get("include_academic", True), state.get("include_web", True)
    requests: dict[tuple[str, str, tuple], asyncio.Task] = {}
    trouble: dict[str, int] = {}
    answered: dict[str, int] = {}

    async def fetch(engine: str, query: str, sites: tuple) -> list[dict]:
        try:
            results = await asyncio.wait_for(
                engines[engine](
                    query, max_results=per_search, **({"sites": sites} if sites else {})
                ),
                timeout=60,
            )
        except Exception as exc:
            reason = exc.reason if isinstance(exc, SearchUnavailable) else type(exc).__name__
            logger.warning("search_failed", engine=engine, error=reason)
            trouble[engine] = trouble.get(engine, 0) + 1
            return []
        answered[engine] = answered.get(engine, 0) + len(results)
        return results

    async def shared(engine: str, query: str, sites: tuple = ()) -> list[dict]:
        key = (engine, " ".join(query.split()), sites if engine == "web" else ())
        if key not in requests:
            requests[key] = asyncio.create_task(fetch(*key))
        return await requests[key]

    async def retrieve(task: dict) -> list[tuple[dict, list[dict], float]]:
        query = task.get("search_query") or state["query"]
        engine = task.get("target_engine", "openalex")
        if not academic:
            engine = "web"
        elif engine not in engines or (engine == "web" and not web):
            engine = "openalex"
        sites = tuple(task.get("sites") or ())
        if not (academic or web):
            return []
        # What a field cites most stands beside what matches the words best.
        beside = ["europepmc"] if engine in ("openalex", "pubmed") and not brief else []
        results, *more = await asyncio.gather(
            shared(engine, query, sites), *(shared(name, query) for name in beside)
        )
        lists = [(task, results, 1.0)] + [(task, rows, 0.5) for rows in more]
        if not results and academic:
            # Another index may know the subject, or take the words less strictly.
            other = "openalex" if engine != "openalex" and "openalex" not in trouble else "crossref"
            names = [name for name in (other, "pubmed") if name != engine]
            found = await asyncio.gather(*(shared(name, query) for name in names))
            lists += [(task, rows, 1.0) for rows in found]
        if web and engine != "web" and not any(rows for _, rows, _ in lists):
            lists.append((task, await shared("web", query), 1.0))
        return lists

    tasks = searches_for(state)[:12]
    batches = (
        await asyncio.gather(*(retrieve(task) for task in tasks)) if len(existing) < budget else []
    )
    lists = [row for batch in batches for row in batch]
    skipped: list[str] = []

    async def extra(step: str, work, nothing):
        """A step that only adds sources must not cost the run what it already has."""
        try:
            return await work
        except ResearchError:
            raise
        except Exception as exc:
            logger.error("extra_search_failed", step=step, error_type=type(exc).__name__)
            skipped.append(step)
            return nothing

    subject = subject_of(state.get("plan") or tasks)
    ranked, cited, landmark = weighed(lists, subject, {}), Counter(), []
    if first_round and academic and not brief:
        reviews = [s for _, s in ranked if is_review(s) and on_subject(s, subject)]
        if reviews:
            cited, landmark = await extra(
                "Reference lists of reviews", landmarks(reviews), (cited, landmark)
            )
        for work in landmark:
            work["found_through"] = "references"
            lane = "independent" if is_review(work) else "primary"
            lists.append(({"lane": lane}, [work], 0.5))
        ranked = weighed(lists, subject, cited)
    # Indexes match loosely. Stray papers go last, or out when enough of the rest are relevant.
    relevant = [pair for pair in ranked if on_subject(pair[1], subject)]
    strays = [pair for pair in ranked if not on_subject(pair[1], subject)]
    ranked = relevant if len(relevant) >= ENOUGH and not room.wide else relevant + strays

    def unseen(pairs: list[tuple[dict, dict]]) -> list[tuple[dict, dict]]:
        rows = []
        for task, result in pairs:
            url, doi = result.get("url", ""), (result.get("doi") or "").casefold()
            title = result.get("title", "").casefold().strip()
            if url in seen_urls or (doi and doi in seen_dois) or (title and title in seen_titles):
                continue
            seen_urls.add(url)
            seen_dois.add(doi)
            seen_titles.add(title)
            rows.append((task, result))
        return rows

    fresh = unseen(ranked)
    space = max(0, budget - len(existing) - len(own))
    left: list[dict] = []
    chosen = await choose(state, fresh, space, left=left) if fresh and space else []
    chosen = [({"lane": "primary"}, source) for source in own] + chosen
    today, retracted, sources = date.today().isoformat(), [], list(existing)
    looking_for = f"{state['query']} {' '.join(task.get('search_query', '') for task in tasks)}"

    async def admit(pairs: list[tuple[dict, dict]], pages: int, **marks) -> tuple[list[dict], int]:
        """Number the sources that still stand and open their text."""
        records = [
            {
                **result,
                "accessed_at": today,
                "lane": task.get("lane", "primary"),
                "passage": result.get("passage") or result.get("snippet", ""),
                **marks,
            }
            for task, result in pairs
        ]
        kept, gone = await without_retracted(records)
        retracted.extend(gone)
        for number, source in enumerate(kept, len(sources) + 1):
            source["source_id"] = f"S-{number:02d}"
        sources.extend(kept)
        return kept, await read_sources(kept, looking_for, pages, room)

    async def chase(papers: list[dict]) -> list[tuple[dict, dict]]:
        """Follow the chosen papers to what they cite and what cites them."""
        query = " ".join(sorted(subject)[:6]) or state["query"]
        found = await leads(papers, subject, query)
        pairs = [({"lane": "independent"}, work) for work in found]
        pairs = unseen([pair for pair in pairs if on_subject(pair[1], subject)])
        return await choose(state, pairs, chased_room, papers, left) if pairs else []

    pages = room.pages.get(depth, 6)
    added, opened = await admit(chosen, pages)
    if not sources:
        if trouble and not answered:
            raise ResearchError(
                "The scholarly indexes did not answer. Check your internet connection and try again in a few minutes."
            )
        raise ResearchError(
            "No usable sources were retrieved. Reword the question, or allow more source types."
        )
    chased, traced = [], []
    if chased_room and time_for_more(state, 0.3):
        chased, more = await admit(
            await extra("Reference lists", chase(added), []),
            chased_room,
            found_through="references",
        )
        added, opened = added + chased, opened + more
    if academic and not brief and added:
        originals = await extra("Original studies", trace_originals(state, added, sources), [])
        traced, more = await admit(
            [({"lane": "primary"}, study) for study in originals], len(originals), traced=True
        )
        added, opened = added + traced, opened + more
    followed = sum(source.get("found_through") == "references" for source in added)
    # A page points to its study by address until the study has a number.
    numbered = {source["url"]: source["source_id"] for source in sources}
    names, withdrawn = set(numbered.values()), {source.get("url") for source in retracted}
    for source in sources:
        if source.get("original") and source["original"] not in names:
            if source["original"] in withdrawn:
                # A page that retells a retracted study can support nothing.
                source |= {"passage": "", "snippet": "", "excerpts": [], "retells_retracted": True}
            source["original"] = numbered.get(source["original"], "")
    relate(sources)
    round_number = state.get("current_iteration", 0) + 1
    logger.info(
        "researcher_completed", job_id=state.get("job_id"), new=len(added), total=len(sources)
    )
    return {
        "sources": sources,
        "follow_ups": [],
        "status": "verifying",
        "current_iteration": round_number,
        "step_logs": state.get("step_logs", [])
        + [
            {
                "node": "researcher",
                "title": "Gathered sources" if first_round else "Searched again for what was open",
                "detail": f"{len(added) - len(own)} new sources from {len(requests)} searches"
                + (f", chosen from {len(fresh)}" if len(fresh) > len(added) else "")
                + (f", and {len(own)} of your own documents" if own else "")
                + f"; {opened} opened in full text."
                + (f" {followed} came from reference lists and later citations." * bool(followed))
                + (f" {len(traced)} are the original studies behind web pages." * bool(traced))
                + (f" {len(retracted)} left out because they were retracted." * bool(retracted))
                + (f" {' and '.join(skipped)} could not be searched." * bool(skipped))
                + trouble_note(trouble, answered),
                "round": round_number,
                "search_calls": len(requests),
                "retracted": [
                    {"title": s.get("title", ""), "url": s.get("url", "")} for s in retracted
                ],
                "left_out": left,
                "unanswered": {ENGINE_NAMES[engine]: count for engine, count in trouble.items()},
                "vectors": [] if first_round else tasks,
                "sources": [
                    {
                        "source_id": s["source_id"],
                        "title": s.get("title", ""),
                        "lane": s.get("lane", "primary"),
                        "source_type": s.get("source_type", "web"),
                        "read": s.get("read", "excerpt"),
                        "found_through": "original" if s.get("traced") else s.get("found_through"),
                    }
                    for s in added
                ],
            }
        ],
    }
