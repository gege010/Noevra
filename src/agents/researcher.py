"""Researcher: search from every lane, then open the most promising sources."""

from __future__ import annotations

import asyncio
from datetime import date

import structlog

from src.agents.calls import ResearchError
from src.agents.evidence import has_text
from src.agents.reading import excerpt, read_page, terms
from src.agents.state import AgentState
from src.agents.tools import (
    arxiv_search,
    crossref_search,
    openalex_search,
    pubmed_search,
    tavily_search,
)

logger = structlog.get_logger()

PER_SEARCH = {"quick": 4, "standard": 6, "deep": 8}
PAGES_TO_READ = {"quick": 3, "standard": 6, "deep": 10}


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


def readable_url(source: dict) -> str:
    """The address most likely to hold readable full text."""
    if source.get("source_type") == "arxiv" and source.get("arxiv_id"):
        return f"https://arxiv.org/html/{source['arxiv_id']}"
    if source.get("open_url"):
        return source["open_url"]
    return source.get("url", "") if source.get("source_type") == "web" else ""


async def read_sources(sources: list[dict], question: str, limit: int) -> int:
    """Attach question-relevant excerpts from full text; the abstract always stays."""
    wanted = terms(question)
    ranked = sorted(
        (s for s in sources if readable_url(s)),
        key=lambda s: -len(wanted & terms(f"{s.get('title', '')} {s.get('passage', '')}")),
    )[:limit]
    semaphore = asyncio.Semaphore(4)

    async def read(source: dict) -> bool:
        async with semaphore:
            text = await read_page(readable_url(source))
        if len(text) < 1500:
            return False
        # The plan's words find the method; the title's words find the result.
        found = [
            excerpt(text, wanted, 1200),
            excerpt(text, wanted | terms("result found effect increase decrease percent"), 1200),
        ]
        source["excerpts"] = list(dict.fromkeys(found))
        source["read"] = "full text"
        return True

    return sum(await asyncio.gather(*(read(source) for source in ranked)))


async def researcher_node(state: AgentState) -> dict:
    existing = list(state.get("sources", []))
    seen_urls = {s.get("url") for s in existing if s.get("url")}
    seen_dois = {s["doi"].casefold() for s in existing if s.get("doi")}
    seen_titles = {s["title"].casefold().strip() for s in existing if s.get("title")}
    depth = state.get("depth", "standard")
    per_search = PER_SEARCH.get(depth, 6)
    limit = state.get("sources_limit", 20)
    first_round = not state.get("current_iteration", 0)
    # Keep room to act on what the first round fails to settle.
    may_return = state.get("max_iterations", 1) > 1 and depth != "quick"
    budget = round(limit * 0.7) if first_round and may_return and limit >= 10 else limit

    engines = {
        "openalex": openalex_search,
        "crossref": crossref_search,
        "pubmed": pubmed_search,
        "arxiv": arxiv_search,
        "web": tavily_search,
    }
    academic, web = state.get("include_academic", True), state.get("include_web", True)
    semaphore = asyncio.Semaphore(3)
    requests: dict[tuple[str, str], asyncio.Task] = {}

    async def fetch(engine: str, query: str) -> list[dict]:
        async with semaphore:
            try:
                return await asyncio.wait_for(
                    engines[engine](query, max_results=per_search), timeout=25
                )
            except Exception as exc:
                logger.warning("search_failed", engine=engine, error=type(exc).__name__)
                return []

    async def shared(engine: str, query: str) -> list[dict]:
        key = (engine, " ".join(query.split()))
        if key not in requests:
            requests[key] = asyncio.create_task(fetch(*key))
        return await requests[key]

    async def retrieve(task: dict) -> tuple[dict, list[dict]]:
        query = task.get("search_query") or state["query"]
        engine = task.get("target_engine", "openalex")
        if not academic:
            engine = "web"
        elif engine not in engines or (engine == "web" and not web):
            engine = "openalex"
        results = await shared(engine, query) if academic or web else []
        if not results and academic and engine != "crossref":
            results = await shared("crossref", query)
        return task, results

    tasks = searches_for(state)[:12]
    batches = (
        await asyncio.gather(*(retrieve(task) for task in tasks)) if len(existing) < budget else []
    )
    # Take one result from each search in turn, so no lane can spend the whole budget.
    ranked = [
        (task, results[index])
        for index in range(per_search)
        for task, results in batches
        if index < len(results)
    ]

    def usefulness(pair: tuple[dict, dict]) -> tuple[bool, bool]:
        task, source = pair
        text = f"{source.get('title', '')} {source.get('snippet', '')}"
        return not has_text(source), not terms(task.get("search_query", "")) & terms(text)

    ranked.sort(key=usefulness)
    today, added = date.today().isoformat(), []
    for task, result in ranked:
        if len(existing) + len(added) >= budget:
            break
        url, doi = result.get("url", ""), (result.get("doi") or "").casefold()
        title = result.get("title", "").casefold().strip()
        if url in seen_urls or (doi and doi in seen_dois) or (title and title in seen_titles):
            continue
        seen_urls.add(url)
        seen_dois.add(doi)
        seen_titles.add(title)
        added.append(
            {
                **result,
                "source_id": f"S-{len(existing) + len(added) + 1:02d}",
                "accessed_at": today,
                "lane": task.get("lane", "primary"),
                "passage": result.get("passage") or result.get("snippet", ""),
            }
        )
    sources = existing + added
    if not sources:
        raise ResearchError(
            "No usable sources were retrieved. Reword the question, or allow more source types."
        )
    opened = await read_sources(
        added,
        f"{state['query']} {' '.join(task.get('search_query', '') for task in tasks)}",
        PAGES_TO_READ.get(depth, 6),
    )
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
                "detail": f"{len(added)} new sources from {len(requests)} searches; {opened} opened in full text.",
                "round": round_number,
                "search_calls": len(requests),
                "vectors": [] if first_round else tasks,
                "sources": [
                    {
                        "source_id": s["source_id"],
                        "title": s.get("title", ""),
                        "lane": s.get("lane", "primary"),
                        "source_type": s.get("source_type", "web"),
                        "read": s.get("read", "excerpt"),
                    }
                    for s in added
                ],
            }
        ],
    }
