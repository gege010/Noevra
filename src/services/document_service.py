"""The person's own documents: read once on this computer, kept as text beside the library."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re

import structlog

from src.agents.reading import paper_body, pdf_document, terms
from src.agents.tools import crossref_record
from src.config import get_settings

logger = structlog.get_logger()

MAX_BYTES = 40_000_000
MAX_DOCUMENTS = 10
NAME = re.compile(r"[0-9a-f]{20}")
DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"<>]+", re.IGNORECASE)


class DocumentError(ValueError):
    """A reason the person can act on."""


def folder() -> Path:
    return get_settings().data_dir / "documents"


def _path(document_id: str) -> Path | None:
    # The name reaches a file path, so it must be one this module made.
    return folder() / f"{document_id}.json" if NAME.fullmatch(document_id) else None


def load(document_id: str) -> dict | None:
    path = _path(document_id)
    if not path or not path.is_file():
        return None
    return json.loads(path.read_text("utf-8"))


def missing(document_ids: list[str]) -> list[str]:
    return [name for name in document_ids if not ((path := _path(name)) and path.is_file())]


def forget(document_id: str) -> None:
    path = _path(document_id)
    if path:
        path.unlink(missing_ok=True)


def summary(document: dict) -> dict:
    """What the page needs to show; never the text itself."""
    keys = ("id", "title", "file_name", "pages", "words")
    return {key: document.get(key) for key in keys}


def as_source(document: dict) -> dict:
    """A source record like any other, with its text still to be cut to the question."""
    record = document.get("record") or {}
    return {
        "title": document["title"],
        "authors": record.get("authors") or document.get("authors") or [],
        "published_date": record.get("published_date") or "",
        "journal": record.get("journal") or "",
        "doi": record.get("doi") or "",
        "url": record.get("url") or "",
        "source_type": "pdf",
        "document_id": document["id"],
        "file_name": document["file_name"],
        "snippet": document["text"][:1500],
        "read": "full text",
    }


def _title(meta: str, file_name: str) -> str:
    meta = " ".join(meta.split())
    usable = len(meta) > 8 and " " in meta
    if usable and not re.search(r"microsoft word|untitled|\.(docx?|tex|indd|pdf)\b", meta, re.I):
        return meta[:300]
    return re.sub(r"[_\s]+", " ", Path(file_name).stem).strip()[:300] or "Untitled document"


async def _published_record(text: str) -> dict:
    """The publisher's record, when the first page names this document's own DOI."""
    opening = text[:4000]
    for match in list(DOI.finditer(opening))[:2]:
        record = await crossref_record(match[0].rstrip(".,;)]"))
        wanted = terms(record.get("title", "")) if record else set()
        # A first page may also name a DOI it cites, so the title has to be there too.
        if wanted and len(wanted & terms(opening)) >= 0.8 * len(wanted):
            return record
    return {}


async def add(file_name: str, body: bytes) -> dict:
    """Read a document and keep its text. The same file is kept once."""
    if not body:
        raise DocumentError("This file is empty.")
    if len(body) > MAX_BYTES:
        raise DocumentError("This file is larger than 40 MB.")
    file_name = Path(file_name.replace("\\", "/")).name[:200] or "document"
    document_id = hashlib.sha256(body).hexdigest()[:20]
    known = load(document_id)
    if known:
        return summary(known)
    details: dict = {"title": "", "authors": [], "pages": None}
    if body[:1024].lstrip().startswith(b"%PDF"):
        found = await asyncio.to_thread(pdf_document, body)
        if found is None:
            raise DocumentError("This PDF could not be opened. It may be damaged or locked.")
        details = found
        text = paper_body(found["text"])
        if len(text) < 200:
            raise DocumentError(
                "No text was found in this PDF. It is probably a scan; run it through text recognition first."
            )
    elif Path(file_name).suffix.casefold() in (".txt", ".md", ".markdown"):
        try:
            text = " ".join(body.decode("utf-8-sig").split())
        except UnicodeDecodeError:
            raise DocumentError("This text file is not saved as UTF-8.") from None
        if len(text) < 20:
            raise DocumentError("This file holds too little text to check anything against.")
    else:
        raise DocumentError("Add a PDF, a Markdown file or a plain text file.")
    record = await _published_record(text)
    document = {
        "id": document_id,
        "file_name": file_name,
        "title": record.get("title") or _title(details["title"], file_name),
        "authors": details["authors"],
        "pages": details["pages"],
        "words": len(text.split()),
        "record": record,
        "text": text,
    }
    folder().mkdir(parents=True, exist_ok=True)
    path = folder() / f"{document_id}.json"
    path.write_text(json.dumps(document, ensure_ascii=False), "utf-8")
    logger.info("document_added", pages=details["pages"], words=document["words"])
    return summary(document)
