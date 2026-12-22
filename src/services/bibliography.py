"""BibTeX records that state only what the source record states."""

from __future__ import annotations

import re
import unicodedata

from src.agents.reading import STOPWORDS

_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def _clean(value) -> str:
    return "".join(_SPECIAL.get(char, char) for char in " ".join(str(value or "").split()))


def _key(source: dict, number: int) -> str:
    authors = source.get("authors") or []
    word = next(
        (
            w
            for w in re.findall(r"[^\W\d_]+", source.get("title", ""))
            if len(w) > 3 and w.casefold() not in STOPWORDS
        ),
        "",
    )
    surname = authors[0].split()[-1] if authors and authors[0].split() else "source"
    raw = f"{surname}{str(source.get('published_date') or '')[:4]}{word}"
    plain = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]", "", plain).lower() or f"source{number}"


def to_bibtex(sources: list[dict]) -> str:
    entries, used = [], set()
    for number, source in enumerate(sources, 1):
        key = base = _key(source, number)
        suffix = 2
        while key in used:
            key, suffix = f"{base}{suffix}", suffix + 1
        used.add(key)
        journal = source.get("journal")
        fields = {
            "title": "{" + _clean(source.get("title") or "Untitled") + "}",
            "author": " and ".join(_clean(a) for a in source.get("authors") or [] if a),
            "year": str(source.get("published_date") or "")[:4],
            "journal": _clean(journal),
            "doi": source.get("doi") or "",
            "eprint": source.get("arxiv_id") or "",
            "url": source.get("url") or "",
            "urldate": source.get("accessed_at") or "",
        }
        body = "\n".join(f"  {name} = {{{value}}}," for name, value in fields.items() if value)
        entries.append(f"@{'article' if journal else 'misc'}{{{key},\n{body}\n}}\n")
    return "\n".join(entries) or "% No bibliographic records found.\n"
