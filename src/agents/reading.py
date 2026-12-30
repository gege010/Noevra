"""Read public pages safely and pick the passages that bear on a question."""

from __future__ import annotations

import asyncio
from io import BytesIO
import ipaddress
import logging
import math
import re
import socket
from collections import Counter
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
import httpx
import structlog

logger = structlog.get_logger()

MAX_BYTES = 3_000_000
NAMED = {"User-Agent": "Noevra/1.0 (https://github.com/gege010/Noevra)"}
# Reports and papers are often published only as PDF, and those are larger.
MAX_PDF_BYTES = 25_000_000
MAX_PDF_PAGES = 400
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
    # A word that stands in every part of a long text says little about where to look.
    held = [terms(block) & wanted for block in joined]
    spread = Counter(term for found in held for term in found)
    weight = {term: math.log(1 + len(joined) / count) for term, count in spread.items()}

    def value(index: int) -> float:
        block = joined[index]
        # Results carry figures; how a study was done stands early in the paper.
        # A table is dense with them whatever it is about, so its words must earn its place.
        figures = min(len(re.findall(r"\d", block)) / 40, 1 if " | " in block else 3)
        return sum(weight[term] for term in held[index]) + figures + (index < 3)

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


TABLE_ROWS = 120
TABLE_TEXT = 16000
FIGURE = re.compile(r"\d")


def _cell(tag) -> str:
    text = " ".join(tag.get_text(" ", strip=True).split())
    # A full stop and a capital inside a cell would end the sentence that the row becomes.
    return re.sub(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])", ", ", text).rstrip(" .:;")


def _grid(table) -> list[tuple[bool, list[str]]]:
    """Rows of cells, each marked as heading or not, with merged cells repeated where they reach."""
    held: dict[tuple[int, int], str] = {}
    rows = []
    for y, row in enumerate(table.find_all("tr")):
        cells, x = [], 0
        tags = row.find_all(["td", "th"], recursive=False)
        for tag in tags:
            while (y, x) in held:
                x += 1
            wide, tall = (
                min(int(value), 40) if (value := str(tag.get(name) or "")).isdigit() else 1
                for name in ("colspan", "rowspan")
            )
            text = _cell(tag)
            for down in range(max(tall, 1)):
                for along in range(max(wide, 1)):
                    held[y + down, x + along] = text
            x += max(wide, 1)
        width = max((column for line, column in held if line == y), default=-1) + 1
        cells = [held.get((y, column), "") for column in range(width)]
        heading = row.find_parent("thead") is not None or (
            bool(tags) and all(tag.name == "th" for tag in tags)
        )
        rows.append((heading, cells))
    return rows


def table_text(table, name: str) -> str:
    """A table as one sentence for each row, every figure beside its column's heading.

    Trials state most of their results only in tables. A row must make sense alone, because a
    quoted passage is judged and shown without the rest of the table.
    """
    rows = _grid(table)
    if rows and not any(heading for heading, _ in rows):
        rows[0] = (True, rows[0][1])
    heads: list[str] = []
    group, lines = "", []
    for heading, cells in rows:
        if heading:
            size = max(len(heads), len(cells))
            above, cells = heads + [""] * (size - len(heads)), cells + [""] * (size - len(cells))
            heads = [
                part if not top or part == top else f"{top}, {part}" if part else top
                for top, part in zip(above, cells)
            ]
            continue
        filled = [cell for cell in cells if cell]
        if len(set(filled)) == 1:
            # A line across the table names the rows under it.
            group = filled[0][:120]
            continue
        if not filled or not any(FIGURE.search(cell) for cell in cells[1:]):
            continue
        label = ", ".join(dict.fromkeys(part for part in (group, cells[0]) if part))
        label = f"{label}: " if label else ""
        values = [
            f"{heads[n]}: {cell}" if n < len(heads) and heads[n] else cell
            for n, cell in enumerate(cells[1:], 1)
            if cell
        ]
        lines.append(f"{name} | {label}{'; '.join(values)}.")
        if len(lines) >= TABLE_ROWS:
            break
    text = ""
    for line in lines:
        if len(text) + len(line) > TABLE_TEXT:
            break
        text += line + " "
    return text.strip()


def _name(*parts: str) -> str:
    """What a table calls itself, short enough to stand in front of every row."""
    text = ", ".join(part.strip(" .:") for part in parts if part.strip(" .:"))
    text = re.sub(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])", ", ", " ".join(text.split())).replace(".,", ",")
    return (text if len(text) <= 160 else text[:160].rsplit(" ", 1)[0]) or "Table"


def _put_in_line(soup, tag, text: str) -> None:
    """Replace a table by its sentences, as a paragraph where it stood."""
    if text:
        paragraph = soup.new_tag("p")
        paragraph.string = text
        (tag.find_parent("p") or tag).insert_after(paragraph)
    tag.extract()


def page_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(
        ["script", "style", "nav", "footer", "header", "noscript", "aside", "form", "button", "svg"]
        # Formulas carry their source code beside what a reader sees.
        + ["annotation", "annotation-xml"]
    ):
        tag.extract()
    for node in soup.select(
        "[class*=reference], [class*=bibliograph], [class*=ltx_bib], [id*=reference], [role=doc-bibliography]"
    ):
        node.extract()
    for table in soup.find_all("table"):
        # Pages also use tables to arrange text. Those hold other tables or whole paragraphs.
        if table.find("table") or table.find_parent("table"):
            continue
        cells = table.find_all(["td", "th"])
        if len(cells) < 4 or any(len(cell.get_text()) > 600 for cell in cells):
            continue
        caption = table.find("caption") or (
            figure.find("figcaption") if (figure := table.find_parent("figure")) else None
        )
        _put_in_line(soup, table, table_text(table, _name(_cell(caption) if caption else "")))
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
    for tag in soup.body(["fig", "ref-list", "supplementary-material"]):
        tag.extract()
    for tag in soup.body.select("xref[ref-type=bibr], table-wrap xref"):
        tag.extract()
    for tag in soup.body("table-wrap"):
        label, caption = tag.find("label"), tag.find("caption")
        table = tag.find("table")
        name = _name(*(_cell(part) if part else "" for part in (label, caption)))
        _put_in_line(soup, tag, table_text(table, name) if table else "")
    blocks = [" ".join(node.get_text(" ", strip=True).split()) for node in soup.body.find_all("p")]
    # Without their numbers, citations leave empty brackets behind.
    text = " ".join(block for block in blocks if len(block) >= 60)
    text = re.sub(r"\s*[\[(][\s,;–-]*[\])]", "", text)
    # A space before a figure such as .05 belongs there.
    return re.sub(r"\s+([.,;:)\]])(?!\d)", r"\1", text)


def untitled(title: str) -> bool:
    """Whether a title is missing, or is an address, a file name or a program's own label."""
    title = title.strip()
    return len(title) < 9 or bool(
        re.search(r"^(?:https?:|www\.)|microsoft word|untitled|[■●]", title, re.I)
        or re.search(r"\.(?:docx?|tex|indd|pdf|pptx?|xlsx?|aspx?|html?)\b", title, re.I)
        # A single word or a date names nothing.
        or len(re.findall(r"[^\W\d_]{2,}", title)) < 2
    )


def headline(page) -> str:
    """The largest type on a first page, which is where a document states its title."""
    runs: list[tuple[float, str]] = []

    def visit(text, _cm, matrix, _font, size) -> None:
        if text.strip():
            scale = abs(matrix[3]) or abs(matrix[1]) or 1
            runs.append((round(size * scale, 1), " ".join(text.split())))

    try:
        page.extract_text(visitor_text=visit)
    except Exception:
        return ""
    # A lone initial or a figure set in large type is decoration.
    for size in sorted({size for size, _ in runs}, reverse=True)[:3]:
        found = " ".join(text for each, text in runs if each == size)
        if 15 <= len(found) <= 250 and len(re.findall(r"[^\W\d_]{2,}", found)) >= 3:
            return found
    return ""


def pdf_document(body: bytes) -> dict | None:
    """Text and stated details of a PDF, or None when it cannot be opened."""
    from pypdf import PdfReader

    # Slightly malformed files are common and still readable, so their warnings are noise.
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(BytesIO(body))
        pages = []
        for page in reader.pages[:MAX_PDF_PAGES]:
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                pages.append("")
        meta = reader.metadata or {}
        return {
            "text": pdf_text(pages),
            "pages": len(reader.pages),
            "title": " ".join(str(meta.get("/Title") or "").split()),
            "headline": headline(reader.pages[0]) if reader.pages else "",
            "authors": [
                name.strip()
                for name in re.split(r";|,| and ", str(meta.get("/Author") or ""))
                if " " in name.strip()
            ][:5],
        }
    except Exception as exc:
        logger.info("pdf_not_read", error_type=type(exc).__name__)
        return None


def pdf_text(pages: list[str]) -> str:
    """Running text: words split at line ends are joined, repeated page headers dropped."""
    rows = [[line.strip() for line in page.splitlines() if line.strip()] for page in pages]
    edges = Counter(line for page in rows for line in {*page[:2], *page[-2:]})
    repeated = {line for line, count in edges.items() if count > 2 and count * 3 > len(rows)}
    lines = [
        line
        for page in rows
        for line in page
        if line not in repeated and not re.fullmatch(r"[\d\s|/.-]{1,12}", line)
    ]
    text = re.sub(r"(?<=[a-z])[-\u00ad]\n(?=[a-z])", "", "\n".join(lines))
    return " ".join(text.replace("\x00", "").split())


def paper_body(text: str) -> str:
    """The text before its reference list, which names other people's findings."""
    cut = None
    for cut in re.finditer(
        r"\b(?:References|REFERENCES|Bibliography|Daftar Pustaka|DAFTAR PUSTAKA)\b", text
    ):
        pass
    return text[: cut.start()].strip() if cut and cut.start() > 0.5 * len(text) else text


async def read_page(url: str, details: dict | None = None) -> str:
    """Readable text of a public page or PDF, or an empty string when it cannot be read.

    The title the document gives itself is put in `details`, when that is passed.
    """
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
                # Wikipedia answers only programs that say who runs them.
                wiki = parts.hostname.endswith(".wikipedia.org")
                async with client.stream("GET", url, headers=NAMED if wiki else None) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    if response.status_code != 200:
                        return ""
                    kind = response.headers.get("content-type", "")
                    pdf = "pdf" in kind or ("octet" in kind and parts.path.endswith(".pdf"))
                    if not pdf and "html" not in kind:
                        return ""
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > (MAX_PDF_BYTES if pdf else MAX_BYTES):
                            break
                    if pdf:
                        # Half a PDF cannot be opened, unlike half a page.
                        if len(body) > MAX_PDF_BYTES:
                            return ""
                        found = await asyncio.to_thread(pdf_document, bytes(body))
                        if found and details is not None:
                            stated = found["title"]
                            details["title"] = found["headline"] if untitled(stated) else stated
                        return paper_body(found["text"]) if found else ""
                    html = bytes(body).decode(response.encoding or "utf-8", "replace")
                    return await asyncio.to_thread(page_text, html)
    except Exception as exc:
        logger.info("page_not_read", error_type=type(exc).__name__)
    return ""
