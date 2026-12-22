"""Multi-source tool definitions for scientific research and verification."""

from __future__ import annotations
import asyncio
import html
import re
import httpx
import structlog
from src.agents.reading import STOPWORDS
from src.config import get_settings
from src.exceptions.handlers import TavilyRateLimitError, ArxivAPIError

logger = structlog.get_logger()
settings = get_settings()


async def crossref_search(query: str, max_results: int = 8) -> list[dict]:
    """
    Search millions of peer-reviewed scientific journal articles via CrossRef REST API.
    Covers IEEE, Nature, Springer, Elsevier, Wiley, ACM, PLOS, etc.
    No API key required.
    """
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": "Noevra/3.0 (https://github.com/gege010/Noevra)"}
        ) as client:
            resp = await client.get(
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
            if resp.status_code != 200:
                logger.warning("crossref_api_error", status=resp.status_code)
                return []

            data = resp.json()
            items = data.get("message", {}).get("items", [])
            results = []
            for item in items:
                title = " ".join(item.get("title", []))
                if not title:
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
                    abstract[:3000] if abstract else f"Published in {journal} ({year}). DOI: {doi}"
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
    except Exception as exc:
        logger.warning("crossref_search_failed", error=str(exc))
        return []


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
                "snippet": abstract[:3000]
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


async def openalex_search(query: str, max_results: int = 8) -> list[dict]:
    """
    Search scholarly works across all disciplines, ranked by relevance and use.
    """
    params = {
        "search": query,
        "per-page": min(max_results, 15),
        "filter": "has_abstract:true,is_retracted:false",
        "select": "doi,display_name,publication_year,type,authorships,primary_location,"
        "best_oa_location,cited_by_count,abstract_inverted_index",
    }
    if settings.openalex_api_key:
        params["api_key"] = settings.openalex_api_key
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get("https://api.openalex.org/works", params=params, timeout=20.0)
        if resp.status_code != 200:
            logger.warning("openalex_api_error", status=resp.status_code)
            return []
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
                    "snippet": abstract[:3000],
                    "url": url,
                    "open_url": openly.get("landing_page_url") or "",
                    "doi": doi,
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
        logger.info("openalex_search_done", results_count=len(results))
        return results
    except Exception as exc:
        logger.warning("openalex_search_failed", error_type=type(exc).__name__)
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
            resp = await client.get(
                esearch_url,
                params={
                    "db": "pubmed",
                    "term": query,
                    "retmode": "json",
                    "retmax": min(max_results, 10),
                    "sort": "relevance",
                },
                timeout=15.0,
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            id_list = data.get("esearchresult", {}).get("idlist", [])
            if not id_list:
                return []

            # 2. Fetch the records themselves: summaries omit the abstract.
            record_resp = await client.get(
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                params={"db": "pubmed", "id": ",".join(id_list), "retmode": "xml"},
                timeout=15.0,
            )
            if record_resp.status_code != 200:
                return []
            results = _parse_pubmed(record_resp.text)
            logger.info("pubmed_search_done", results_count=len(results))
            return results
    except Exception as exc:
        logger.warning("pubmed_search_failed", error=str(exc))
        return []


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
        arxiv_id_match = re.search(r"arxiv.org/abs/([^\s]+)", entry)
        results.append(
            {
                "title": _plain(title.group(1)) if title else "Unknown",
                "snippet": _plain(summary.group(1) if summary else "")[:3000],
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
    await asyncio.sleep(1.0)
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                "https://export.arxiv.org/api/query",
                params={
                    "search_query": _arxiv_query(query),
                    "start": 0,
                    "max_results": min(max_results, 30),
                    "sortBy": "relevance",
                },
                timeout=25.0,
            )
            if resp.status_code != 200:
                raise ArxivAPIError(f"ArXiv API error: {resp.status_code}")
            results = _parse_arxiv_atom(resp.text)
            logger.info("arxiv_search_done", results_count=len(results))
            return results
    except ArxivAPIError:
        raise
    except Exception as exc:
        logger.warning("arxiv_search_failed", error=str(exc))
        return []


async def tavily_search(query: str, max_results: int = 10) -> list[dict]:
    """
    Search the web and news using Tavily API.
    """
    if not settings.tavily_api_key:
        logger.warning("tavily_api_key_not_configured_falling_back")
        return await open_web_search(query, max_results=max_results)

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": settings.tavily_api_key,
                    "query": query,
                    "max_results": min(max_results, 20),
                    "include_answer": False,
                    "include_raw_content": False,
                },
                timeout=25.0,
            )
            if resp.status_code == 429:
                logger.warning("tavily_rate_limit_exceeded")
                raise TavilyRateLimitError("Tavily search rate limit reached.")
            if resp.status_code != 200:
                logger.warning(f"tavily_api_error_{resp.status_code}_falling_back")
                return await open_web_search(query, max_results=max_results)
            data = resp.json()
            results = data.get("results", [])
            logger.info("tavily_search_done", results_count=len(results))
            return [
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": r.get("content", ""),
                    "source_type": "web",
                    "read": "excerpt",
                }
                for r in results
            ]
    except TavilyRateLimitError:
        raise
    except Exception as exc:
        logger.warning("tavily_search_failed_falling_back", error=str(exc))
        return await open_web_search(query, max_results=max_results)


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
                headers={"User-Agent": "Noevra/3.0 (https://github.com/gege010/Noevra)"},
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
