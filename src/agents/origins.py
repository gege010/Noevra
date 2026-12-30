"""Where evidence comes from: the study behind a news page, the work around a paper, shared data.

A search finds what matches its words. Careful reviewers also open the study a page retells,
follow reference lists and later citations, leave out retracted work, and notice when two
papers rest on the same data. Models only name what to look for. Code decides what matches.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import json
import re

import structlog
from pydantic import BaseModel, Field, field_validator

from src.agents.calls import ResearchError, ask_json
from src.agents.capacity import capacity
from src.agents.evidence import UNTRUSTED_DATA, corpus_passages, dated, has_text
from src.agents.llm_factory import create_llm
from src.agents.reading import excerpt, terms
from src.agents.tools import (
    SearchUnavailable,
    crossref_notices,
    crossref_search,
    doi_in,
    pubmed_search,
    works_by_doi,
    works_citing,
)

logger = structlog.get_logger()

# Originals added on top of the source budget: each replaces a retelling, not a search result.
ORIGINALS = 3
REVIEW = re.compile(
    r"meta-?\s?analy|systematic(?:ally)? review|umbrella review|pooled analysis|scoping review",
    re.IGNORECASE,
)
MENTIONS_STUDY = re.compile(
    r"\b(?:stud(?:y|ies)|trials?|meta-analys[ie]s|researchers|journal|published in|"
    r"studi|penelitian|peneliti|jurnal|uji klinis|meta-analisis)\b",
    re.IGNORECASE,
)
# A cohort called by its name, such as the Framingham Heart Study.
COHORT = re.compile(
    r"\b((?:[A-Z][\w'’-]+\s+){1,6}?(?:Study|Cohort|Biobank|Trial))\b(?!\s+(?:Group|Investigators))"
)
# Words that describe any study, and projects that estimate instead of following people.
NAMELESS = terms(
    "a an the this that our in of from for and we both each one another present current new first "
    "study cohort trial biobank randomized randomised controlled clinical prospective retrospective "
    "longitudinal observational case control cross sectional pilot multicenter multicentre national "
    "population based experimental qualitative phase global burden disease"
)
REGISTERED = re.compile(r"\b(?:NCT\d{8}|ISRCTN\d{8}|ACTRN\d{14}|ChiCTR[\w-]{8,})\b")


def is_review(source: dict) -> bool:
    start = f"{source.get('title', '')} {(source.get('snippet') or '')[:300]}"
    return bool(REVIEW.search(start)) or "cochrane" in source.get("journal", "").casefold()


def everything(source: dict) -> str:
    return " ".join([source.get("title", ""), *corpus_passages(source)])


async def without_retracted(sources: list[dict]) -> tuple[list[dict], list[dict]]:
    """Sources that still stand, with their reference lists, and those that were retracted."""
    notices = await crossref_notices([source["doi"] for source in sources if source.get("doi")])
    kept, gone = [], []
    for source in sources:
        notice = notices.get((source.get("doi") or "").casefold(), {})
        if notice.get("retracted") and not source.get("document_id"):
            gone.append(source)
            continue
        if notice.get("cites"):
            source["cites"] = notice["cites"]
        kept.append(source)
    return kept, gone


def distinct_figures(text: str) -> set[str]:
    """Figures particular enough to recognise a study by: no years and no small whole numbers."""
    text = re.sub(r"(?<=\d)[ ,.\u00a0\u2009\u202f](?=\d{3}(?!\d))", "", text)
    found = set(re.findall(r"\d+(?:\.\d+)?", text.replace("\u00b7", ".")))
    return {n for n in found if ("." in n or len(n) > 2) and not re.fullmatch(r"(?:19|20)\d\d", n)}


def cohorts(source: dict) -> set[frozenset[str]]:
    """Named cohorts in a title and abstract, as the words that make the name particular."""
    text = f"{source.get('title', '')}. {source.get('snippet') or ''}"
    names = (terms(name.replace("-", " ")) - NAMELESS for name in COHORT.findall(text))
    return {frozenset(name) for name in names if name}


def people(source: dict) -> set[str]:
    """Exact counts of a thousand or more in an abstract, which are mostly its participants."""
    found = distinct_figures(source.get("snippet") or "")
    return {n for n in found if "." not in n and len(n) > 3 and len(n.rstrip("0")) > 3}


def surnames(source: dict) -> set[str]:
    return {name.split()[-1].casefold() for name in source.get("authors") or [] if name.split()}


def alike(one: str, other: str) -> float:
    a, b = terms(one), terms(other)
    return len(a & b) / len(a | b) if a and b else 0.0


def same_study(page: dict, study: dict, title: str = "") -> bool:
    """Whether a page retells this study. Names and figures must agree, not only the topic."""
    text = everything(page)
    if study.get("doi") and study["doi"].casefold() in {
        doi_in(text).casefold(),
        (page.get("stated_doi") or "").casefold(),
    }:
        return True
    named = terms(study.get("title", ""))
    if not named or len(named & terms(text)) < 0.5 * len(named):
        return False
    year, written = str(study.get("published_date", ""))[:4], dated(page)[:4]
    if year and written and year > written:
        return False
    if alike(study["title"], title) >= 0.8 and len(named) >= 5:
        return True
    shared = distinct_figures(study.get("snippet") or "") & distinct_figures(text)
    # An exact count such as 153,902 people belongs to one study.
    exact = any(len(n.rstrip("0")) > 4 and "." not in n for n in shared)
    words = set(re.findall(r"[^\W\d_][\w-]+", text.casefold()))
    journal = terms(study.get("journal", ""))
    authored = bool(surnames(study) & words) and bool(journal) and journal <= terms(text)
    return exact or len(shared) >= 2 or authored


class Mention(BaseModel):
    page: int
    title: str = Field(min_length=8, max_length=300)
    keywords: list[str] = []
    journal: str = ""
    year: str = ""
    # A page that covers many studies does not retell any one of them.
    only_subject: bool = False

    @field_validator("keywords", mode="before")
    @classmethod
    def listed(cls, value):
        rows = value if isinstance(value, list) else str(value or "").split(",")
        return [" ".join(re.findall(r"[^\W_][\w-]*", str(row))) for row in rows if str(row).strip()]

    @field_validator("journal", "year", mode="before")
    @classmethod
    def bare(cls, value):
        text = " ".join(re.findall(r"[^\W_]+", str(value or "")))
        return re.sub(r"^the\s+", "", text, flags=re.IGNORECASE)[:100]


class Mentions(BaseModel):
    studies: list[Mention]

    @field_validator("studies", mode="before")
    @classmethod
    def usable(cls, value):
        """One study without a title must not cost the others."""
        rows = value if isinstance(value, list) else []
        return [r for r in rows if isinstance(r, dict) and len(str(r.get("title") or "")) >= 8]


MENTION_SYSTEM = """You read web pages that report research, to find the studies they retell so that the original papers can be opened.

Name a study only when the page reports its findings and they bear on the question. Give its title as the page has it, or else what it studied and its design in the words a paper's title would use, always in English. In "keywords" list 3 to 6 short terms, the most particular first: the treatment or cause, then the outcome, then the population. Give "journal" and "year" of publication when the page states them. "only_subject" is true when the page exists to report this one study, as a news item does, and false for guidance, overviews and pages that cover several. When several pages report the same study, give one entry for each page. Leave out pages that report no particular study."""


async def trace_originals(state: dict, added: list[dict], sources: list[dict]) -> list[dict]:
    """Find the papers that newly added web pages retell. Links them and returns the new papers."""
    scholarly = [s for s in sources if s.get("source_type") != "web" and has_text(s)]
    for page in sources:
        # A page of an earlier round, whose study may have arrived only now.
        if page.get("reports") and not page.get("original"):
            match = next((s for s in scholarly if same_study(page, s, page["reports"])), None)
            page["original"] = match["source_id"] if match else ""
    pages = [
        source
        for source in added
        if source.get("source_type") == "web"
        and not source.get("original")
        and MENTIONS_STUDY.search(everything(source))
    ][:6]
    if not pages:
        return []
    size = 3000 if capacity(state).wide else 1000
    marks = terms("study trial published journal researcher meta-analysis participants authors")
    rows = [
        {
            "page": n,
            "title": page.get("title", "")[:200],
            "text": excerpt(" ".join(corpus_passages(page)), marks, size),
        }
        for n, page in enumerate(pages, 1)
    ]
    mentions: list[Mention] = []
    try:
        answer = await ask_json(
            create_llm,
            state,
            MENTION_SYSTEM + UNTRUSTED_DATA,
            f"""Question: {state["query"]}

Pages:
{json.dumps(rows, ensure_ascii=False)}

Give at most 8 entries, the most important first. Return only this JSON:
{{"studies": [{{"page": 1, "title": "title or description of the study", "keywords": ["term", "term"], "journal": "", "year": "", "only_subject": true}}]}}""",
            Mentions,
            max_tokens=1200,
        )
        mentions = [row for row in answer.studies if 0 < row.page <= len(pages)][:8]
    except ResearchError:
        raise
    except Exception as exc:
        logger.warning("mentions_not_read", error_type=type(exc).__name__)

    async def search(engine, query: str) -> list[dict]:
        try:
            return await engine(query, max_results=6)
        except (SearchUnavailable, TimeoutError):
            return []

    async def candidates(mention: Mention) -> list[dict]:
        # Two terms with the journal and year find a paper that a full title in other words misses.
        few = " ".join(mention.keywords[:2])
        year = mention.year if re.fullmatch(r"(?:19|20)\d\d", mention.year) else ""
        place = f' AND "{mention.journal}"[journal]' if mention.journal else ""
        place += f" AND {year}[dp]" if year else ""
        queries = dict.fromkeys(q for q in (few and few + place, mention.title) if q)
        found = await asyncio.gather(
            search(crossref_search, f"{mention.title} {mention.journal} {year}".strip()),
            *(search(pubmed_search, q) for q in queries),
        )
        return [row for rows in found for row in rows]

    stated = {doi for page in pages if (doi := page.get("stated_doi") or doi_in(everything(page)))}
    by_doi, *searched = await asyncio.gather(
        works_by_doi(sorted(stated)), *(candidates(mention) for mention in mentions)
    )
    new: list[dict] = []
    named = Counter(mention.page for mention in mentions)
    for mention, found in zip(mentions, searched):
        page = pages[mention.page - 1]
        wanted, told = (
            terms(f"{mention.title} {' '.join(mention.keywords)}"),
            distinct_figures(everything(page)),
        )
        # A protocol or an editorial may carry the same title, but not the results.
        rows = sorted(
            [*by_doi, *found],
            key=lambda row: len(distinct_figures(row.get("snippet") or "") & told),
            reverse=True,
        )
        alone = mention.only_subject and named[mention.page] == 1
        if alone:
            page["reports"] = mention.title
        # A paper already in hand comes first, then what the search found.
        for study in [*scholarly, *new, *rows]:
            words = terms(study.get("title", ""))
            if not has_text(study) or len(words & wanted) < 0.5 * len(words):
                continue
            if not same_study(page, study, mention.title):
                continue
            known = next(
                (s for s in [*scholarly, *new] if s is study or same_record(s, study)), None
            )
            if not known:
                if len(new) >= ORIGINALS:
                    break
                known = study
                new.append(study)
            if alone:
                page["original"] = known.get("source_id") or known["url"]
            break
    return new


def same_record(one: dict, other: dict) -> bool:
    dois = [(source.get("doi") or "").casefold() for source in (one, other)]
    if all(dois):
        return dois[0] == dois[1]
    return one.get("title", "").casefold().strip() == other.get("title", "").casefold().strip()


REVIEWS = 40  # reviews whose reference lists are read together
LANDMARKS = 40


async def landmarks(reviews: list[dict]) -> tuple[Counter, list[dict]]:
    """What the reviews that a search found cite: how many cite each work, and the works most do.

    Reviewers spent months finding the trials of a field. A study that several of them cite
    belongs before the reader even when its own title does not match a search.
    """
    reviews = [review for review in reviews if review.get("doi")][:REVIEWS]
    notices = await crossref_notices([review["doi"] for review in reviews])
    counts: Counter = Counter()
    for review in reviews:
        notice = notices.get(review["doi"].casefold(), {})
        if not notice.get("retracted"):
            counts.update({row["doi"] for row in notice.get("cites") or []})
    held = {review["doi"].casefold() for review in reviews}
    wanted = [doi for doi, count in counts.most_common(LANDMARKS) if count > 1 and doi not in held]
    works = [work for work in await works_by_doi(wanted) if has_text(work)]
    place = {doi: n for n, doi in enumerate(wanted)}
    works.sort(key=lambda work: place.get(work["doi"].casefold(), len(wanted)))
    return counts, works


async def leads(seeds: list[dict], subject: set[str], query: str) -> list[dict]:
    """What the chosen papers cite, and later work that cites them, on the same subject."""
    seeds = [seed for seed in seeds if seed.get("doi")]
    if not seeds:
        return []
    counts: Counter = Counter()
    titles: dict[str, str] = {}
    for seed in seeds:
        for row in {row["doi"]: row for row in seed.get("cites") or []}.values():
            counts[row["doi"]] += 1
            titles[row["doi"]] = titles.get(row["doi"]) or row["title"]
    held = {seed["doi"].casefold() for seed in seeds}

    def promise(doi: str) -> tuple[int, int]:
        # What several papers cite is a landmark of the field. A title on the subject helps.
        # An index may answer with another DOI than the one asked for, of a merged record.
        named = terms(titles.get(doi, ""))
        return counts[doi] + (len(named & subject) > len(subject) // 2), counts[doi]

    wanted = [doi for doi in sorted(counts, key=promise, reverse=True) if doi not in held]
    wanted = [doi for doi in wanted if promise(doi)[0] > 1 or not titles[doi]][:40]
    found = await works_by_doi([*(seed["doi"] for seed in seeds[:15]), *wanted])
    known = [work for work in found if work["doi"].casefold() in held]
    cited = [work for work in found if work["doi"].casefold() not in held]
    cited.sort(key=lambda work: promise(work["doi"].casefold()), reverse=True)
    citing = await works_citing(known or seeds, query)
    # Alternate, so that neither older landmarks nor recent work fills the list alone.
    mixed = [
        rows[index]
        for index in range(max(len(cited), len(citing)))
        for rows in (citing, cited)
        if index < len(rows)
    ]
    return [work for work in mixed if has_text(work)]


def retelling(page: dict) -> str:
    """The study a page says it reports, when that study was not found for certain."""
    unsure = page.get("source_type") == "web" and not page.get("original")
    return page.get("reports", "") if unsure else ""


def likely_same(page: dict, other: dict) -> bool:
    """Whether a page that names no figures or authors probably retells this study.

    It is never enough to replace the page by the study. It only keeps the two from being
    counted as two studies, which errs on the side of caution.
    """
    told, study = retelling(page), retelling(other)
    if not told:
        return False
    if other.get("source_type") == "web":
        return bool(study) and alike(told, study) >= 0.5
    named = terms(other.get("title", ""))
    year, written = str(other.get("published_date", ""))[:4], dated(page)[:4]
    return (
        len(named) >= 4
        and len(named & terms(told)) >= 0.7 * len(named)
        and is_review(other) == bool(REVIEW.search(told))
        and not (year and written and year > written)
    )


def relate(sources: list[dict]) -> None:
    """Mark on each source the others that rest on the same data."""
    registered, followed = {}, {s["source_id"]: cohorts(s) for s in sources}
    for source in sources:
        source["shares"] = []
        found = set(REGISTERED.findall(everything(source)))
        # A text that names several trials discusses them; one that names one reports it.
        registered[source["source_id"]] = found if len(found) == 1 else set()
    cites = {s["source_id"]: {row["doi"] for row in s.get("cites") or []} for s in sources}

    def link(one: dict, other: dict, how: str, back: str) -> None:
        one["shares"].append({"source_id": other["source_id"], "how": how})
        other["shares"].append({"source_id": one["source_id"], "how": back})

    for position, one in enumerate(sources):
        for other in sources[position + 1 :]:
            a, b = one["source_id"], other["source_id"]
            if one.get("original") == b:
                link(one, other, "retells", "retold")
                continue
            if other.get("original") == a:
                link(other, one, "retells", "retold")
                continue
            if one.get("original") and one["original"] == other.get("original"):
                link(one, other, "sibling", "sibling")
                continue
            if likely_same(one, other) or likely_same(other, one):
                pages = retelling(one) and retelling(other)
                first, back = (
                    ("likely", "likely_retold") if retelling(one) else ("likely_retold", "likely")
                )
                link(one, other, *(("likely_sibling",) * 2 if pages else (first, back)))
                continue
            if "web" in (one.get("source_type"), other.get("source_type")):
                continue
            reviews = is_review(one), is_review(other)
            if alike(one.get("title", ""), other.get("title", "")) >= 0.8 and surnames(
                one
            ) & surnames(other):
                link(one, other, "version", "version")
            elif not any(reviews) and registered[a] & registered[b]:
                link(one, other, "trial", "trial")
            elif not any(reviews) and (
                (len(followed[a]) == 1 and followed[a] == followed[b])
                or (people(one) & people(other) and surnames(one) & surnames(other))
            ):
                link(one, other, "cohort", "cohort")
            elif all(reviews):
                both, fewer = cites[a] & cites[b], min(len(cites[a]), len(cites[b]))
                if len(both) >= 5 and len(both) >= 0.25 * fewer:
                    link(one, other, "overlap", "overlap")
            elif any(reviews):
                review, study = (one, other) if reviews[0] else (other, one)
                if (study.get("doi") or "-").casefold() in cites[review["source_id"]]:
                    link(study, review, "included", "pools")


def independent(ids: set[str], sources: list[dict]) -> int:
    """How many of these sources rest on data of their own."""
    linked: dict[str, set[str]] = {name: set() for name in ids}
    for source in sources:
        if source.get("source_id") in ids:
            shares = {row["source_id"] for row in source.get("shares") or []}
            linked[source["source_id"]] = shares & ids
    chosen: set[str] = set()
    for name in sorted(linked, key=lambda name: (len(linked[name]), name)):
        if not linked[name] & chosen:
            chosen.add(name)
    return len(chosen)


def prefer_originals(ledger: list[dict], sources: list[dict]) -> None:
    """Where a claim quotes both a study and a page that retells it, the study is enough."""
    original = {s.get("source_id"): s["original"] for s in sources if s.get("original")}
    for claim in ledger:
        held = {(entry["source_id"], entry.get("stance")) for entry in claim["evidence"]}
        claim["evidence"] = [
            entry
            for entry in claim["evidence"]
            if (original.get(entry["source_id"]), entry.get("stance")) not in held
        ]
