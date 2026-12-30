"""Multi-source tool definitions for scientific research and verification."""

from __future__ import annotations
import asyncio
from email.utils import parsedate_to_datetime
import html
import re
import time
from urllib.parse import quote, unquote, urlsplit
from weakref import WeakKeyDictionary

import httpx
import structlog
from src.agents.reading import STOPWORDS, article_text
from src.config import get_settings
from src.exceptions.handlers import TavilyRateLimitError

logger = structlog.get_logger()
settings = get_settings()

USER_AGENT = {"User-Agent": "Noevra/1.0 (https://github.com/gege010/Noevra)"}
# Seconds between requests that each public index asks anonymous readers to keep.
PACE = {"api.crossref.org": 1.1, "export.arxiv.org": 3.0, "eutils.ncbi.nlm.nih.gov": 0.4}
PATIENCE = 6.0
_turns: WeakKeyDictionary = WeakKeyDictionary()
_next_turn: dict[str, float] = {}
_resting: dict[str, float] = {}


class SearchUnavailable(Exception):
    """An index did not answer. This is not the same as finding nothing."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def _get(client: httpx.AsyncClient, url: str, **options) -> httpx.Response:
    """One polite request: in turn, retried once when brief, and never into a closed door."""
    host = urlsplit(url).hostname or ""
    turns = _turns.setdefault(asyncio.get_running_loop(), {})
    for attempt in range(3):
        if _resting.get(host, 0) > time.monotonic():
            raise SearchUnavailable("busy")
        async with turns.setdefault(host, asyncio.Semaphore(1 if host in PACE else 3)):
            wait = _next_turn.get(host, 0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            _next_turn[host] = time.monotonic() + PACE.get(host, 0)
            try:
                response = await client.get(url, **options)
            except httpx.HTTPError as exc:
                logger.warning("index_unreachable", host=host, error_type=type(exc).__name__)
                if attempt:
                    raise SearchUnavailable("unreachable") from None
                pause = 1.0
            else:
                if response.status_code == 200:
                    return response
                logger.warning("index_refused", host=host, status=response.status_code)
                if response.status_code != 429 and response.status_code < 500:
                    raise SearchUnavailable("refused")
                try:
                    pause = float(response.headers.get("Retry-After") or 1.5 * (attempt + 1))
                except ValueError:
                    pause = 1.5 * (attempt + 1)
                if pause > PATIENCE:
                    _resting[host] = time.monotonic() + min(pause, 300)
                    raise SearchUnavailable("busy")
        if attempt < 2:
            await asyncio.sleep(pause)
    raise SearchUnavailable("busy")


async def crossref_search(query: str, max_results: int = 8) -> list[dict]:
    """
    Search millions of peer-reviewed scientific journal articles via CrossRef REST API.
    Covers IEEE, Nature, Springer, Elsevier, Wiley, ACM, PLOS, etc.
    No API key required.
    """
    try:
        async with httpx.AsyncClient(headers=USER_AGENT) as client:
            resp = await _get(
                client,
                "https://api.crossref.org/works",
                params={
                    "query": query,
                    "rows": min(max_results, 15),
                    "sort": "relevance",
                    # A record without an abstract can be cited but never verified.
                    "filter": "has-abstract:true",
                },
                timeout=20.0,
            )
            data = resp.json()
            items = data.get("message", {}).get("items", [])
            results = []
            for item in items:
                title = " ".join(item.get("title", []))
                if not title or withdrawn_record(item):
                    continue
                # Extract author names
                authors = []
                for author in item.get("author", []):
                    given = author.get("given", "")
                    family = author.get("family", "")
                    name = f"{given} {family}".strip()
                    if name:
                        authors.append(name)

                # Extract publication year
                year = ""
                pub_parts = item.get("published", {}).get("date-parts", [[]])[0]
                if pub_parts:
                    year = str(pub_parts[0])

                doi = item.get("DOI", "")
                url = item.get("URL", f"https://doi.org/{doi}" if doi else "")
                journal = (
                    item.get("container-title", [""])[0] if item.get("container-title") else ""
                )
                abstract = item.get("abstract", "")
                if abstract:
                    abstract = _plain(abstract)

                snippet = (
                    abstract[:6000] if abstract else f"Published in {journal} ({year}). DOI: {doi}"
                )

                results.append(
                    {
                        "title": title,
                        "snippet": snippet,
                        "url": url,
                        "doi": doi,
                        "authors": authors[:5],
                        "published_date": year,
                        "journal": journal,
                        "citation_count": item.get("is-referenced-by-count", 0),
                        "source_type": "journal",
                        "read": "abstract" if abstract else "metadata",
                    }
                )
            logger.info("crossref_search_done", results_count=len(results))
            return results
    except SearchUnavailable:
        raise
    except Exception as exc:
        logger.warning("crossref_search_failed", error=str(exc))
        return []


WITHDRAWN_TITLE = re.compile(r"^\W*(?:retracted|withdrawn|removed)\b(?:\s+article)?\s*[:\]]", re.I)


def withdrawn_record(item: dict) -> bool:
    """Whether Crossref, which carries the Retraction Watch list, holds a retraction of a work."""
    notices = {str(row.get("type", "")).lower() for row in item.get("updated-by") or []}
    title = " ".join(item.get("title") or [])
    return bool(
        notices & {"retraction", "withdrawal", "removal"} or WITHDRAWN_TITLE.match(_plain(title))
    )


async def crossref_notices(dois: list[str]) -> dict[str, dict]:
    """What the publishers' register says about works: retracted or not, and what they cite."""
    # A comma would end the filter and start another.
    wanted = [doi for doi in dict.fromkeys(dois) if re.fullmatch(r"10\.\d{4,9}/[^\s,?#]+", doi)]
    if not wanted:
        return {}
    try:
        async with httpx.AsyncClient(headers=USER_AGENT) as client:
            found = await _get(
                client,
                "https://api.crossref.org/works",
                params={
                    "filter": ",".join(f"doi:{doi}" for doi in wanted[:50]),
                    "select": "DOI,title,updated-by,reference",
                    "rows": 50,
                },
                timeout=20.0,
            )
        return {
            item["DOI"].casefold(): {
                "retracted": withdrawn_record(item),
                "cites": [
                    {"doi": row["DOI"].casefold(), "title": row.get("article-title", "")}
                    for row in item.get("reference") or []
                    if row.get("DOI")
                ],
            }
            for item in found.json()["message"]["items"]
        }
    except Exception as exc:
        logger.warning("notices_not_read", error_type=type(exc).__name__)
        return {}


async def crossref_record(doi: str) -> dict:
    """The publisher's record of one work, or nothing when it is unknown."""
    if not re.fullmatch(r"10\.\d{4,9}/[^\s?#]+", doi):
        return {}
    try:
        async with httpx.AsyncClient(headers=USER_AGENT) as client:
            found = await _get(client, f"https://api.crossref.org/works/{quote(doi)}", timeout=8.0)
        item = found.json().get("message") or {}
        dates = (item.get("published") or {}).get("date-parts") or [[]]
        return {
            "title": _plain(" ".join(item.get("title") or [])),
            "authors": [
                name
                for person in (item.get("author") or [])[:5]
                if (name := f"{person.get('given', '')} {person.get('family', '')}".strip())
            ],
            "published_date": str(dates[0][0]) if dates[0] else "",
            "journal": _plain((item.get("container-title") or [""])[0]),
            "doi": item.get("DOI") or doi,
            "url": f"https://doi.org/{item.get('DOI') or doi}",
        }
    except Exception as exc:
        logger.info("record_not_found", error_type=type(exc).__name__)
        return {}


def doi_in(text: str) -> str:
    """The first DOI a text gives, without the punctuation or file name around it."""
    found = re.search(r"\b10\.\d{4,9}/[^\s\"'<>,;|?#]+", text)
    return (
        re.sub(r"(?:[/.](?:full|abstract|pdf|epub|html))*[.)\]]*$", "", found[0]) if found else ""
    )


def _plain(markup: str) -> str:
    """Text of an abstract without its markup, headings kept readable."""
    text = re.sub(r"<(jats:)?title>\s*abstract\s*</(jats:)?title>", " ", markup, flags=re.I)
    text = re.sub(r"</(jats:)?title>", ": ", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+([.,;:)])", r"\1", " ".join(text.split()))


def _parse_pubmed(xml_text: str) -> list[dict]:
    results = []
    for article in re.findall(r"<PubmedArticle>(.*?)</PubmedArticle>", xml_text, re.DOTALL):

        def first(pattern: str) -> str:
            match = re.search(pattern, article, re.DOTALL)
            return _plain(match.group(1)) if match else ""

        if re.search(r"<PublicationType[^>]*>\s*Retracted Publication\s*<", article):
            continue
        pmid = first(r"<PMID[^>]*>(.*?)</PMID>")
        abstract = " ".join(
            _plain(part)
            for part in re.findall(
                r"<AbstractText[^>]*>(.*?)</AbstractText>",
                article.split("<OtherAbstract", 1)[0],
                re.DOTALL,
            )
        )
        journal = first(r"<ISOAbbreviation>(.*?)</ISOAbbreviation>") or first(
            r"<Title>(.*?)</Title>"
        )
        year = first(r"<PubDate>.*?<Year>(\d{4})</Year>") or first(r"<MedlineDate>(\d{4})")
        authors = []
        for person in re.findall(r"<Author\b[^>]*>(.*?)</Author>", article, re.DOTALL):
            names = [
                re.search(rf"<{tag}>(.*?)</{tag}>", person) for tag in ("ForeName", "LastName")
            ]
            name = " ".join(_plain(match.group(1)) for match in names if match)
            if name:
                authors.append(name)
        # The article's own identifiers precede those of the works it cites.
        own = article.split("<ReferenceList>", 1)[0]
        doi = re.search(r'<ArticleId IdType="doi">(.*?)</ArticleId>', own)
        results.append(
            {
                "title": first(r"<ArticleTitle[^>]*>(.*?)</ArticleTitle>").rstrip("."),
                "snippet": abstract[:6000]
                or f"PubMed Study (PMID: {pmid}). Journal: {journal} ({year}).",
                "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                "pmid": pmid,
                "doi": _plain(doi.group(1)) if doi else "",
                "authors": authors[:5],
                "published_date": year,
                "journal": journal,
                "source_type": "pubmed",
                "read": "abstract" if abstract else "metadata",
            }
        )
    return results


def _abstract_from_index(index: dict | None) -> str:
    """OpenAlex publishes abstracts as word positions."""
    words = [(place, word) for word, places in (index or {}).items() for place in places]
    return _plain(" ".join(word for _, word in sorted(words)))


async def _openalex(**params) -> list[dict]:
    """Works from OpenAlex as source records."""
    params["select"] = (
        "id,doi,display_name,publication_year,type,authorships,primary_location,"
        "best_oa_location,cited_by_count,abstract_inverted_index"
    )
    if settings.openalex_api_key:
        params["api_key"] = settings.openalex_api_key
    async with httpx.AsyncClient() as client:
        resp = await _get(client, "https://api.openalex.org/works", params=params, timeout=20.0)
    results = []
    for item in resp.json().get("results", []):
        place = item.get("primary_location") or {}
        openly = item.get("best_oa_location") or {}
        doi = (item.get("doi") or "").removeprefix("https://doi.org/")
        url = item.get("doi") or place.get("landing_page_url") or ""
        abstract = _abstract_from_index(item.get("abstract_inverted_index"))
        if not item.get("display_name") or not url:
            continue
        results.append(
            {
                "title": _plain(item["display_name"]),
                "snippet": abstract[:6000],
                "url": url,
                "open_url": openly.get("landing_page_url") or "",
                "pdf_url": openly.get("pdf_url") or "",
                "doi": doi,
                "openalex_id": (item.get("id") or "").rsplit("/", 1)[-1],
                "authors": [
                    (a.get("author") or {}).get("display_name", "")
                    for a in (item.get("authorships") or [])[:5]
                ],
                "published_date": str(item.get("publication_year") or ""),
                "journal": (place.get("source") or {}).get("display_name") or "",
                "citation_count": item.get("cited_by_count", 0),
                "source_type": "preprint" if item.get("type") == "preprint" else "journal",
                "read": "abstract" if abstract else "metadata",
            }
        )
    return results


async def openalex_search(query: str, max_results: int = 8) -> list[dict]:
    """
    Search scholarly works across all disciplines, ranked by relevance and use.
    """
    try:
        results = await _openalex(
            **{
                "search": query,
                "per-page": min(max_results, 15),
                "filter": "has_abstract:true,is_retracted:false",
            }
        )
        logger.info("openalex_search_done", results_count=len(results))
        return results
    except SearchUnavailable:
        raise
    except Exception as exc:
        logger.warning("openalex_search_failed", error_type=type(exc).__name__)
        return []


async def _europepmc(query: str, max_results: int) -> list[dict]:
    """Works from Europe PMC as source records. It needs no key and knows who cites whom."""
    async with httpx.AsyncClient(headers=USER_AGENT) as client:
        found = await _get(
            client,
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            params={
                "query": query,
                "resultType": "core",
                "format": "json",
                "pageSize": max_results,
            },
            timeout=20.0,
        )
    results = []
    for item in found.json().get("resultList", {}).get("result", []):
        kinds = (item.get("pubTypeList") or {}).get("pubType") or []
        abstract = _plain(re.sub(r"</h4>", ": ", item.get("abstractText") or ""))
        pmid = item.get("pmid") or ""
        if not abstract or not item.get("title") or "Retracted Publication" in kinds:
            continue
        if not pmid and not item.get("doi"):
            continue
        journal = (item.get("journalInfo") or {}).get("journal") or {}
        results.append(
            {
                "title": _plain(item["title"]).rstrip("."),
                "snippet": abstract[:6000],
                "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
                if pmid
                else f"https://doi.org/{item['doi']}",
                "pmid": pmid,
                "doi": item.get("doi") or "",
                "authors": [
                    name
                    for person in ((item.get("authorList") or {}).get("author") or [])[:5]
                    if (
                        name
                        := f"{person.get('firstName', '')} {person.get('lastName', '')}".strip()
                    )
                ],
                "published_date": str(item.get("pubYear") or ""),
                "journal": journal.get("isoabbreviation") or journal.get("title") or "",
                "citation_count": item.get("citedByCount", 0),
                "source_type": "pubmed" if pmid else "preprint",
                "read": "abstract",
            }
        )
    return results


async def europepmc_search(query: str, max_results: int = 10) -> list[dict]:
    """
    The most cited work on a subject, from an index without a key or a daily allowance.

    Its order by relevance rewards short records that repeat the words. Its order by citations
    brings up the large trials and reviews that the other indexes bury.
    """
    words = " ".join(re.findall(r"[^\W_][\w-]*", query))
    try:
        results = await _europepmc(f"{words} sort_cited:y", max_results)
        logger.info("europepmc_search_done", results_count=len(results))
        return results
    except SearchUnavailable:
        raise
    except Exception as exc:
        logger.warning("europepmc_search_failed", error_type=type(exc).__name__)
        return []


async def works_by_doi(dois: list[str]) -> list[dict]:
    """Records with abstracts for known works, from OpenAlex or else from Europe PMC."""
    wanted = [doi for doi in dict.fromkeys(dois) if re.fullmatch(r"10\.\d{4,9}/[^\s,|?#\"]+", doi)]
    if not wanted:
        return []
    try:
        rows = await _openalex(
            **{
                "filter": f"doi:{'|'.join(wanted[:60])},is_retracted:false",
                "per-page": 60,
            }
        )
        if rows:
            return rows
    except Exception as exc:
        logger.info("openalex_lookup_failed", error_type=type(exc).__name__)
    try:
        return await _europepmc(" OR ".join(f'DOI:"{doi}"' for doi in wanted[:40]), 40)
    except Exception as exc:
        logger.warning("works_not_found", error_type=type(exc).__name__)
        return []


async def works_citing(works: list[dict], subject: str, max_results: int = 15) -> list[dict]:
    """Later work on the subject that cites any of these records."""
    names = [work["openalex_id"] for work in works if work.get("openalex_id")]
    if names:
        try:
            return await _openalex(
                **{
                    "search": subject,
                    "filter": f"cites:{'|'.join(names[:20])},has_abstract:true,is_retracted:false",
                    "per-page": max_results,
                }
            )
        except Exception as exc:
            logger.info("openalex_citing_failed", error_type=type(exc).__name__)
    names = [work["pmid"] for work in works if work.get("pmid")]
    if not names:
        return []
    cited = " OR ".join(f"CITES:{pmid}_MED" for pmid in names[:20])
    words = " ".join(re.findall(r"[^\W_][\w-]+", subject))
    try:
        return await _europepmc(f"({cited}) AND ({words})", max_results)
    except Exception as exc:
        logger.warning("citing_not_found", error_type=type(exc).__name__)
        return []


async def pubmed_search(query: str, max_results: int = 6) -> list[dict]:
    """
    Search PubMed/NCBI for biomedical, clinical, pharmacology, and life sciences studies.
    No API key required.
    """
    try:
        async with httpx.AsyncClient() as client:
            # 1. Search for PMIDs
            esearch_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
            resp = await _get(
                client,
                esearch_url,
                params={
                    "db": "pubmed",
                    "term": f"({query}) NOT retracted publication[pt]",
                    "retmode": "json",
                    "retmax": min(max_results, 10),
                    "sort": "relevance",
                },
                timeout=15.0,
            )
            data = resp.json()
            id_list = data.get("esearchresult", {}).get("idlist", [])
            if not id_list:
                return []

            # 2. Fetch the records themselves: summaries omit the abstract.
            record_resp = await _get(
                client,
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                params={"db": "pubmed", "id": ",".join(id_list), "retmode": "xml"},
                timeout=15.0,
            )
            results = _parse_pubmed(record_resp.text)
            logger.info("pubmed_search_done", results_count=len(results))
            return results
    except SearchUnavailable:
        raise
    except Exception as exc:
        logger.warning("pubmed_search_failed", error=str(exc))
        return []


async def open_full_texts(dois: list[str]) -> dict[str, str]:
    """Full text of the papers PubMed Central holds in open access, by lower-case DOI."""
    wanted = [doi for doi in dict.fromkeys(dois) if doi and not re.search(r'["\s]', doi)][:20]
    if not wanted:
        return {}
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    try:
        async with httpx.AsyncClient() as client:
            found = await _get(
                client,
                f"{base}/esearch.fcgi",
                params={
                    "db": "pmc",
                    "term": " OR ".join(f'"{doi}"[DOI]' for doi in wanted),
                    "retmode": "json",
                    "retmax": 20,
                },
                timeout=12.0,
            )
            ids = found.json().get("esearchresult", {}).get("idlist", [])
            if not ids:
                return {}
            record = await _get(
                client,
                f"{base}/efetch.fcgi",
                params={"db": "pmc", "id": ",".join(ids), "retmode": "xml"},
                timeout=20.0,
            )
        return await asyncio.to_thread(_parse_pmc, record.text, {doi.casefold() for doi in wanted})
    except Exception as exc:
        # Abstracts are already in hand, so this only costs depth.
        logger.warning("open_full_text_failed", error_type=type(exc).__name__)
        return {}


def _parse_pmc(xml_text: str, wanted: set[str]) -> dict[str, str]:
    texts = {}
    for article in re.findall(r"<article\b.*?</article>", xml_text, re.DOTALL):
        # The article's own identifier comes first, before those of the works it cites.
        doi = re.search(r'<article-id pub-id-type="doi">\s*(.*?)\s*</article-id>', article)
        name = html.unescape(doi.group(1)).casefold() if doi else ""
        text = article_text(article) if name in wanted else ""
        if text:
            texts[name] = text
    return texts


def _parse_arxiv_atom(xml_text: str) -> list[dict]:
    """Parse ArXiv Atom XML feed into dict list."""
    results = []
    entries = re.findall(r"<entry>(.*?)</entry>", xml_text, re.DOTALL)
    for entry in entries:
        title = re.search(r"<title>(.*?)</title>", entry, re.DOTALL)
        summary = re.search(r"<summary>(.*?)</summary>", entry, re.DOTALL)
        authors = re.findall(r"<name>(.*?)</name>", entry)
        link = re.search(r"<id>(.*?)</id>", entry)
        published = re.search(r"<published>(.*?)</published>", entry)
        comment = re.search(r"<arxiv:comment[^>]*>(.*?)</arxiv:comment>", entry, re.DOTALL)
        if comment and re.search(r"\b(?:has been|is) withdrawn\b", comment.group(1), re.I):
            continue
        arxiv_id_match = re.search(r"arxiv.org/abs/([^\s]+)", entry)
        results.append(
            {
                "title": _plain(title.group(1)) if title else "Unknown",
                "snippet": _plain(summary.group(1) if summary else "")[:6000],
                "url": link.group(1).strip() if link else "",
                "arxiv_id": arxiv_id_match.group(1) if arxiv_id_match else "",
                "authors": [a.strip() for a in authors],
                "published_date": (published.group(1)[:10] if published else ""),
                "source_type": "arxiv",
                "read": "abstract",
            }
        )
    return results


def _arxiv_query(query: str) -> str:
    """Require the most specific words. A bare phrase only constrains its first word."""
    words = [w for w in re.findall(r"[^\W_][\w-]+", query) if w.casefold() not in STOPWORDS]
    words = [w for w in words if w not in ("AND", "OR", "NOT")]
    return " AND ".join(f"all:{word}" for word in words[:5]) or f"all:{query}"


async def arxiv_search(query: str, max_results: int = 8) -> list[dict]:
    """
    Search ArXiv for preprints across Computer Science, AI, Physics, Math, Quantitative Biology.
    """
    try:
        async with httpx.AsyncClient() as client:
            resp = await _get(
                client,
                "https://export.arxiv.org/api/query",
                params={
                    "search_query": _arxiv_query(query),
                    "start": 0,
                    "max_results": min(max_results, 30),
                    "sortBy": "relevance",
                },
                timeout=25.0,
            )
            results = _parse_arxiv_atom(resp.text)
            logger.info("arxiv_search_done", results_count=len(results))
            return results
    except SearchUnavailable:
        raise
    except Exception as exc:
        logger.warning("arxiv_search_failed", error=str(exc))
        return []


def _day(value) -> str:
    """The date of a web page as YYYY-MM-DD, or nothing when it is not known."""
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        found = re.match(r"\d{4}-\d{2}-\d{2}", str(value or ""))
        return found[0] if found else ""


async def _tavily(query: str, max_results: int, only: tuple = ()) -> list[dict]:
    """One request to Tavily, limited to the named sites when there are any."""
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://api.tavily.com/search",
            json={
                "api_key": settings.tavily_api_key,
                "query": query,
                "max_results": min(max_results, 20),
                "include_answer": False,
                "include_raw_content": False,
                "include_published_date": True,
                **({"include_domains": list(only)} if only else {}),
            },
            timeout=25.0,
        )
    if resp.status_code == 429:
        logger.warning("tavily_rate_limit_exceeded")
        raise TavilyRateLimitError("Tavily search rate limit reached.")
    if resp.status_code != 200:
        raise RuntimeError(f"Tavily answered {resp.status_code}")
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("content", ""),
            "published_date": _day(r.get("published_date")),
            "journal": (urlsplit(r.get("url", "")).hostname or "").removeprefix("www."),
            "source_type": "web",
            "stated_doi": doi_in(unquote(r.get("url", ""))),
            "read": "excerpt",
        }
        for r in resp.json().get("results", [])
    ]


async def tavily_search(query: str, max_results: int = 10, sites: tuple = ()) -> list[dict]:
    """
    Search the web and news using Tavily API.

    Named sites are searched on their own and take every other place in the list. Asked
    together with the open web, official pages lose to commercial ones that repeat them.
    """
    if not settings.tavily_api_key:
        logger.warning("tavily_api_key_not_configured_falling_back")
        return await open_web_search(query, max_results=max_results)

    asked = [_tavily(query, max_results, only) for only in ([sites] if sites else []) + [()]]
    found = await asyncio.gather(*asked, return_exceptions=True)
    lists = [rows for rows in found if isinstance(rows, list)]
    if not lists:
        problem = found[-1]
        if isinstance(problem, TavilyRateLimitError):
            raise problem
        logger.warning("tavily_search_failed_falling_back", error_type=type(problem).__name__)
        return await open_web_search(query, max_results=max_results)
    merged: dict[str, dict] = {}
    for index in range(max(map(len, lists))):
        for rows in lists:
            if index < len(rows):
                merged.setdefault(rows[index]["url"], rows[index])
    logger.info("tavily_search_done", results_count=len(merged))
    return list(merged.values())[:max_results]


async def extract_pages(urls: list[str]) -> dict[str, str]:
    """Text of public web pages that did not open directly, by address. Empty without a key."""
    if not settings.tavily_api_key or not urls:
        return {}
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                "https://api.tavily.com/extract",
                headers={"Authorization": f"Bearer {settings.tavily_api_key}"},
                json={"urls": urls[:20], "extract_depth": "basic", "format": "text"},
                timeout=30.0,
            )
        rows = resp.json().get("results", []) if resp.status_code == 200 else []
        return {row["url"]: row["raw_content"] for row in rows if row.get("raw_content")}
    except Exception as exc:
        logger.warning("page_extraction_failed", error_type=type(exc).__name__)
        return {}


async def open_web_search(query: str, max_results: int = 6) -> list[dict]:
    """
    Zero-key open scientific fallback search via Wikipedia API and open web endpoints.
    """
    results = []
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "format": "json",
                    "utf8": 1,
                    "srlimit": min(max_results, 5),
                },
                headers=USER_AGENT,
                timeout=12.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                for item in data.get("query", {}).get("search", []):
                    title = item.get("title", "")
                    clean_snippet = _plain(item.get("snippet", ""))
                    page_id = item.get("pageid", "")
                    results.append(
                        {
                            "title": f"Wikipedia: {title}",
                            "snippet": clean_snippet,
                            "url": f"https://en.wikipedia.org/?curid={page_id}",
                            "source_type": "encyclopedia",
                            "read": "excerpt",
                        }
                    )
    except Exception as exc:
        logger.warning("open_web_search_failed", error=str(exc))
    return results
