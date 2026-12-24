"""Read public pages safely and pick the passages that bear on a question."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
import httpx
import structlog

logger = structlog.get_logger()

MAX_BYTES = 3_000_000
STOPWORDS = frozenset(
    "of in on to by an is as at or if vs we it "
    "about above after again against among and are because been before being between both but can "
    "could did does doing down during each effect effects few for from further had has have having "
    "how impact into its itself more most not now off once only other our out over own same should "
    "some such than that the their them then there these they this those through too under until "
    "very was were what when where which while who whom why will with would your study studies "
    "apa yang dan dari untuk dengan pada adalah bagaimana apakah dalam terhadap antara oleh atau "
    "dampak pengaruh tidak ini itu".split()
)


def terms(text: str) -> set[str]:
    """Content words, lightly stemmed so plurals still match."""
    words = re.findall(r"[^\W_][\w-]{2,}", text.casefold())
    return {re.sub(r"(ies|es|s)$", "", w) or w for w in words if w not in STOPWORDS}


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])", " ".join(text.split()))
    return [part for part in parts if part]


def excerpt(text: str, wanted: set[str], limit: int = 900) -> str:
    """The contiguous run of whole sentences that mentions the most wanted terms."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    rows = sentences(text)
    scores = [len(terms(row) & wanted) + 0.5 * bool(re.search(r"\d", row)) for row in rows]
    best, best_score = "", -1.0
    for start in range(len(rows)):
        size, score, end = 0, 0.0, start
        while end < len(rows) and size + len(rows[end]) + 1 <= limit:
            size += len(rows[end]) + 1
            score += scores[end]
            end += 1
        if score > best_score and end > start:
            best, best_score = " ".join(rows[start:end]), score
    return best or text[:limit].rsplit(" ", 1)[0]


def portions(text: str, wanted: set[str], limit: int) -> list[str]:
    """The paper itself when it fits, otherwise its most relevant stretches in their own order."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return [text]
    blocks, size = [[]], 0
    for row in sentences(text):
        if size > 1500:
            blocks.append([])
            size = 0
        blocks[-1].append(row)
        size += len(row) + 1
    joined = [" ".join(block) for block in blocks]

    def value(index: int) -> float:
        block = joined[index]
        # Results carry figures; how a study was done stands early in the paper.
        figures = min(len(re.findall(r"\d", block)) / 40, 3)
        return len(terms(block) & wanted) + figures + (index < 3)

    chosen, room = set(), limit
    for index in sorted(range(len(joined)), key=value, reverse=True):
        if len(joined[index]) < room:
            chosen.add(index)
            room -= len(joined[index]) + 1
    result: list[str] = []
    for index in sorted(chosen):
        if index - 1 in chosen:
            result[-1] += " " + joined[index]
        else:
            result.append(joined[index])
    return result


async def resolve_public(host: str) -> bool:
    """Refuse loopback, private and link-local targets reached through search results."""
    try:
        rows = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(rows) and all(ipaddress.ip_address(row[4][0]).is_global for row in rows)


def page_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(
        ["script", "style", "nav", "footer", "header", "noscript", "aside", "form", "button", "svg"]
    ):
        tag.extract()
    for node in soup.select(
        "[class*=reference], [class*=bibliograph], [class*=ltx_bib], [id*=reference], [role=doc-bibliography]"
    ):
        node.extract()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    blocks = [
        " ".join(node.get_text(" ", strip=True).split()) for node in root.find_all(["p", "li"])
    ]
    # Short fragments are menus, captions and bylines rather than statements.
    return " ".join(
        block
        for block in blocks
        if len(block) >= 60 and not re.search(r"Google Scholar|CrossRef|PubMed Abstract", block)
    )


def article_text(xml: str) -> str:
    """Body text of one article in the format public archives use (JATS)."""
    soup = BeautifulSoup(xml, "html.parser")
    if not soup.body:
        return ""
    for tag in soup.body(["table-wrap", "fig", "ref-list", "supplementary-material"]):
        tag.extract()
    for tag in soup.body.select("xref[ref-type=bibr]"):
        tag.extract()
    blocks = [" ".join(node.get_text(" ", strip=True).split()) for node in soup.body.find_all("p")]
    # Without their numbers, citations leave empty brackets behind.
    text = " ".join(block for block in blocks if len(block) >= 60)
    text = re.sub(r"\s*[\[(][\s,;–-]*[\])]", "", text)
    return re.sub(r"\s+([.,;:)\]])", r"\1", text)


async def read_page(url: str) -> str:
    """Readable text of a public HTML page, or an empty string when it cannot be read."""
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0 (compatible; Noevra/1.0; research reader)"},
            timeout=httpx.Timeout(12, connect=6),
        ) as client:
            for _ in range(5):
                parts = urlsplit(url)
                if parts.scheme not in ("http", "https") or not parts.hostname:
                    return ""
                if not await resolve_public(parts.hostname):
                    return ""
                async with client.stream("GET", url) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    if response.status_code != 200:
                        return ""
                    if "html" not in response.headers.get("content-type", ""):
                        return ""
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            break
                    html = bytes(body).decode(response.encoding or "utf-8", "replace")
                    return await asyncio.to_thread(page_text, html)
    except Exception as exc:
        logger.info("page_not_read", error_type=type(exc).__name__)
    return ""
