"""Citation markers and reference lists, produced from source records, never by a model."""

from __future__ import annotations

import re


def normalise_citations(text: str) -> str:
    """Reduce the marker styles models use to plain ``[n]`` markers."""
    text = re.sub(r"【\s*(\d{1,3})[^】]*】", r"[\1]", text)

    def expand(match: re.Match) -> str:
        numbers: list[int] = []
        for part in re.split(r"[,;]", match.group(1)):
            ends = [int(n) for n in re.findall(r"\d+", part)]
            if len(ends) == 2 and 0 < ends[1] - ends[0] <= 12:
                numbers += range(ends[0], ends[1] + 1)
            else:
                numbers += ends
        return "".join(f"[{n}]" for n in dict.fromkeys(numbers))

    return re.sub(r"\[(\d{1,3}(?:\s*[,;–-]\s*\d{1,3})+)\](?!\()", expand, text)


def cited_numbers(text: str) -> set[int]:
    return {int(n) for n in re.findall(r"\[(\d{1,6})\](?!\()", text)}


# A marker used as a noun: "Third, [3] is one trial", "since [5] pooled 24 studies".
_AS_NOUN = re.compile(
    r"(?P<before>^|[.!?;:]\s+|(?:^|[.!?]\s+)\w+,\s+|\b(?:since|as|because|but|and|whereas|while|that|in|by|from|than|of|both|with|whether|although|if|when|to|karena|tetapi|dan|sedangkan|bahwa|dalam|oleh|dari|daripada|dengan|jika)\s+)"
    r"\[(?P<n>\d{1,3})\](?=\s+[a-z])",
    re.MULTILINE,
)


def name_studies(text: str, sources: list[dict], language: str = "en") -> str:
    """Give a source its name where the text uses only its number as a word."""

    def named(match: re.Match) -> str:
        n = int(match["n"])
        source = sources[n - 1] if 0 < n <= len(sources) else {}
        people = [author for author in source.get("authors") or [] if author]
        if people:
            family = _escape(people[0].split()[-1])
            others = (" dkk." if language == "id" else " et al.") if len(people) > 1 else ""
            name = ("studi oleh " if language == "id" else "the study by ") + family + others
        elif source.get("journal"):
            name = _escape(source["journal"])
        else:
            return match[0]
        starts = not match["before"] or match["before"].strip()[-1:] in tuple(".!?")
        if starts and people:
            name = name[0].upper() + name[1:]
        return f"{match['before']}{name} [{n}]"

    return _AS_NOUN.sub(named, text)


def _escape(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>|])", r"\\\1", " ".join(str(text or "").split()))


def _name(author: str, family_first: bool) -> str:
    parts = author.split()
    if len(parts) < 2:
        return author
    initials = " ".join(f"{part[0]}." for part in parts[:-1] if part[0].isalpha())
    if not initials:
        return author
    return f"{parts[-1]}, {initials}" if family_first else f"{initials} {parts[-1]}"


def format_reference(source: dict, style: str = "ieee") -> str:
    """One reference in the chosen style, omitting whatever the record does not state."""
    authors = [a for a in source.get("authors") or [] if a]
    names = [_escape(_name(a, style != "ieee")) for a in authors]
    joiner = " & " if style in ("apa", "nature") else " and "
    if len(names) > 3:
        people = f"{names[0]} et al."
    elif len(names) > 1:
        people = ", ".join(names[:-1]) + joiner + names[-1]
    else:
        people = names[0] if names else ""
    title = _escape(source.get("title") or "Untitled source").rstrip(".")
    place = _escape(source.get("journal") or ("arXiv" if source.get("arxiv_id") else ""))
    year = str(source.get("published_date") or "")[:4]
    doi, url = source.get("doi"), source.get("url")
    link = f"https://doi.org/{doi}" if doi else url or ""
    if style == "ieee":
        parts = [f"{people}, " if people else "", f"“{title},”", f" *{place}*," if place else ""]
        return "".join(parts) + (f" {year}." if year else " n.d.") + (f" {link}" if link else "")
    when = f"({year or 'n.d.'})"
    if style == "apa":
        lead = f"{people} {when}. " if people else ""
        tail = "" if people else f" {when}."
        return (
            f"{lead}{title}.{tail}"
            + (f" *{place}*." if place else "")
            + (f" {link}" if link else "")
        )
    if style == "nature":
        return (
            (f"{people} " if people else "")
            + f"{title}."
            + (f" *{place}*" if place else "")
            + f" {when}."
            + (f" {link}" if link else "")
        )
    accessed = f" (Accessed: {source['accessed_at']})" if source.get("accessed_at") else ""
    return (
        (f"{people} {when} " if people else "")
        + f"‘{title}’"
        + ("" if people else f" {when}")
        + (f", *{place}*" if place else "")
        + "."
        + (f" Available at: {link}{accessed}." if link else "")
    )
