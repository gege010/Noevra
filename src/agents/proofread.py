"""Compare every sentence of a draft with the sources it cites, and keep only what they state.

The writer sees checked claims but can still round them up or add a sentence of its own.
A separate reading judges each sentence; code decides what stays, changes or goes.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import re
from typing import Literal

import structlog
from pydantic import BaseModel, Field, field_validator

from src.agents.audit import whole_sentence
from src.agents.calls import ask_json, notify
from src.agents.capacity import capacity
from src.agents.evidence import UNTRUSTED_DATA, dated, corpus_passages
from src.agents.llm_factory import create_llm
from src.agents.reading import excerpt, portions, terms
from src.agents.references import cited_numbers

logger = structlog.get_logger()

AT_A_TIME = 3
MARKERS = re.compile(r"\s*\[\d{1,3}\](?!\()")
FIGURE = re.compile(r"\d+(?:[.,]\d+)*")
YEAR = re.compile(r"\b(?:19|20)\d\d\b")
LEAD = re.compile(r"^\s*(?:(?:[-*+]|\d{1,2}[.)])\s+|>\s*)?")
# A full stop after these does not end a sentence.
SHORT = re.compile(r"(?:\b(?:et al|vs|e\.g|i\.e|cf|ca|approx|Dr|Prof|No|Fig|dkk|dll)|\b[A-Z])\.$")

LINKING = re.compile(
    r"^(?:additionally|also|furthermore|moreover|in addition|however|therefore|thus|hence|selain itu|namun|lebih lanjut|oleh karena itu|karena itu|dengan demikian),\s+",
    re.IGNORECASE,
)

# A sentence that only points back at the one before it.
POINTING = re.compile(
    r"^(?:this|these|those|such|that|both|hal ini|hal tersebut|ini|temuan ini|kedua(?:nya)?)\b",
    re.IGNORECASE,
)

# Talk about how the report was made. Its reader never sees a ledger.
WORKINGS = re.compile(
    r"\bledger\b|\b(?:contested|unverified) claims?\b|\bmarked (?:as )?(?:un)?verified\b",
    re.IGNORECASE,
)

# Researchers credited by name in running text.
CREDITED = re.compile(
    r"(?P<name>[A-Z][\w'’-]+)(?P<rest>,?\s+(?:et al\b\.?|and (?:his |her |their )?colleagues\b|"
    r"dkk\b\.?|dan (?:rekan(?:-rekan)?(?:nya)?|kawan-kawan)\b))"
)

PROOF_SYSTEM = """You compare sentences of a report with the texts of the sources they cite. You did not write the report. You are given everything the sources say; what is not there is not known.

For every sentence choose one verdict:
- "stated": the texts say this, together or alone. Plain rewording, translation, rounding and a fair summary of several texts are fine.
- "partly": the texts say some of it, but it adds or overstates something: a result, a figure, a comparison, a population, a cause, a degree of certainty.
- "absent": the texts do not say it. This includes a statement that other studies exist, or do not exist, when no text says so.
- "open": it asserts nothing about the subject. It only says that the evidence here leaves something unsettled, or that research is needed.

Check the comparison group of every result. If the text compares with usual habits, a placebo or no treatment and the sentence names another alternative, the verdict is "absent".

A sentence may cite the wrong source. Judge it by all the texts, and name in "found_in" the numbers of the sources that say it.
"unmatched_figures" lists numbers that occur in none of the texts. They are usually wrong.
For "partly", copy into "added" the exact words of the sentence that go beyond the texts. If you cannot point at such words, the verdict is "stated". Also give "correction": the same sentence cut down to what the texts state, in the same language, adding nothing. Otherwise leave both empty."""


# A long report also reasons about its evidence, and good reasoning is not an invention.
PROOF_WIDE = """

Some sentences weigh the evidence instead of reporting it, for example that a result rests on one small trial, that two studies point in different directions, or that they measured different outcomes. Judge the facts they rest on: "stated" when those are in the texts and the conclusion follows from them, "partly" or "absent" when a fact is missing or the conclusion goes further. That a study did not report or measure something is "absent" unless its text says so, because the text here may be only part of it."""


class Reading(BaseModel):
    n: int
    verdict: Literal["stated", "partly", "absent", "open"]
    found_in: list[int] = []
    added: str = ""
    correction: str = ""

    @field_validator("verdict", mode="before")
    @classmethod
    def lower(cls, value):
        return str(value).strip().lower()

    @field_validator("found_in", mode="before")
    @classmethod
    def numbers(cls, value):
        rows = value if isinstance(value, list) else [value]
        return [int(row) for row in rows if str(row).isdigit()]

    @field_validator("correction", "added", mode="before")
    @classmethod
    def text(cls, value):
        return value if isinstance(value, str) else ""


class Readings(BaseModel):
    readings: list[Reading] = Field(min_length=1)


SUBJECT_SYSTEM = """A sentence that opened a paragraph is being removed. Say whether the sentence after it can still be understood alone.

If the reader could no longer tell which treatment, group, place or thing "after" is about, rewrite "after" so that it names it, taking the name from "removed" and changing nothing else. Take over no judgement or finding from "removed". If "after" is clear alone, give an empty string. Keep its language."""


class Named(BaseModel):
    n: int
    after: str = ""


class Subjects(BaseModel):
    rows: list[Named]


@dataclass
class Headings:
    """The section names the report always uses. They assert nothing themselves."""

    opening: str
    disagree: str
    remaining: str
    strength: str = ""

    def role(self, heading: str) -> str:
        names = {
            "opening": self.opening,
            "disagree": self.disagree,
            "remaining": self.remaining,
            "strength": self.strength,
        }
        text = heading.strip("# *").casefold()
        return next((role for role, name in names.items() if name and name.casefold() == text), "")


@dataclass
class Unit:
    """One thing the report asserts: a sentence, a heading or a table row."""

    text: str
    kind: str
    line: int
    sources: set[int]


def split_sentences(text: str) -> list[str]:
    """Sentences with the citation markers that follow them; joined, they give the text back."""
    parts, start = [], 0
    for end in re.finditer(r"[.!?][\"”’')*]*(?:\s*\[\d{1,3}\](?!\())*\s+(?=[^\sa-z])", text):
        if SHORT.search(text[start : end.start() + 1]):
            continue
        parts.append(text[start : end.end()])
        start = end.end()
    return [*parts, text[start:]] if text[start:] else parts


def units_of(lines: list[str], names: Headings) -> list[Unit]:
    """What there is to check. The section on what remains open asserts nothing to check."""
    units: list[Unit] = []
    section: list[Unit] = []
    skipping = False

    def close() -> None:
        # A heading, or a paragraph without markers, rests on what its section cites.
        cited = set().union(*(unit.sources for unit in section)) if section else set()
        for unit in section:
            unit.sources = unit.sources or cited
        section.clear()

    for number, line in enumerate(lines):
        heading = re.match(r"(#{1,6})\s+(.*)", line)
        if heading:
            if len(heading[1]) > 1:
                close()
            role = names.role(heading[2])
            skipping = role == "remaining"
        if skipping or not line.strip():
            continue
        if heading:
            asserts = not role and not heading[2].strip().endswith("?")
            found = [] if not asserts else [Unit(heading[2].strip(), "heading", number, set())]
        elif line.lstrip().startswith("|"):
            following = lines[number + 1] if number + 1 < len(lines) else ""
            if re.fullmatch(r"[\s|:-]+", line) or re.fullmatch(r"\s*\|[\s|:-]+", following):
                continue
            found = [Unit(line.strip(), "row", number, cited_numbers(line))]
        else:
            body = line[LEAD.match(line).end() :]
            found = [
                Unit(part.strip(), "sentence", number, cited_numbers(part))
                for part in split_sentences(body)
            ]
            # Markers often stand once, after the last sentence they belong to.
            for unit in found:
                unit.sources = unit.sources or cited_numbers(body)
        found = [unit for unit in found if len(MARKERS.sub("", unit.text).split()) > 3]
        units += found
        section += found
    close()
    every = set().union(*(unit.sources for unit in units)) if units else set()
    for unit in units:
        unit.sources = unit.sources or every
    return units


def figures(text: str) -> set[str]:
    return {number.replace(",", ".") for number in FIGURE.findall(MARKERS.sub("", text))}


def unmatched(text: str, known: set[str]) -> list[str]:
    """Figures no source gives, allowing for one that was rounded."""

    def rounds_to(number: str) -> bool:
        places = len(number.partition(".")[2])
        for other in known:
            try:
                if len(other.partition(".")[2]) > places and (
                    abs(float(other) - float(number)) <= 0.5 * 10**-places + 1e-9
                ):
                    return True
            except ValueError:
                continue
        return False

    return sorted(n for n in figures(text) - known if not rounds_to(n))


def plain(text: str) -> str:
    """Letters and digits only, so typography cannot hide a match."""
    return re.sub(r"[\W_]+", " ", MARKERS.sub("", text).casefold()).strip()


def full_text(source: dict) -> str:
    return " ".join(
        [source.get("title", ""), str(source.get("published_date", "")), *corpus_passages(source)]
    )


def source_text(source: dict, ledger: list[dict], wanted: set[str], limit: int) -> list[str]:
    """What a source says: first the passages already matched, then the text nearest the draft."""
    passages = [
        whole_sentence(entry["passage"], source) or entry["passage"]
        for claim in ledger
        for entry in claim.get("evidence", [])
        if entry.get("source_id") == source.get("source_id") and entry.get("passage")
    ]
    texts, room = [], limit
    for text in [*passages, *(source.get("details") or [])]:
        if room < 200 or any(text in known for known in texts):
            continue
        texts.append(excerpt(text, wanted, room))
        room -= len(texts[-1])
    rest = [text for text in corpus_passages(source) if not any(text in known for known in texts)]
    if room < 200 or not rest:
        return texts
    if sum(map(len, rest)) <= room:
        return texts + rest
    # What answers may stand at the end of a long text, so take the parts that fit best.
    return texts + (portions(" ".join(rest), wanted, room) or [excerpt(rest[0], wanted, room)])


def credited_rightly(unit: Unit, sources: list[dict], language: str = "en") -> str:
    """The sentence without a researcher's name that none of its sources carries.

    A question or an overview may name a study nobody collected, and a small model then credits
    its authors with the findings of another one.
    """
    cited = [sources[n - 1] for n in unit.sources if 0 < n <= len(sources)]
    held = " ".join(f"{' '.join(s.get('authors') or [])} {full_text(s)}" for s in cited).casefold()
    whose = "para peneliti studi itu" if language == "id" else "the study's authors"

    def checked(match: re.Match) -> str:
        if not cited or match["name"].casefold() in held:
            return match[0]
        starts = not MARKERS.sub("", unit.text[: match.start()]).strip(" *_")
        return whose[0].upper() + whose[1:] if starts else whose

    return CREDITED.sub(checked, unit.text)


async def read_units(
    state: dict, units: list[Unit], sources: list[dict], ledger: list[dict]
) -> dict[int, Reading]:
    """One verdict per unit, by position. Raises when the reading cannot be completed."""
    result: dict[int, Reading] = {}
    used = sorted({n for unit in units for n in unit.sources if 0 < n <= len(sources)})
    known = set().union(*(figures(full_text(sources[n - 1])) for n in used))
    room = capacity(state)
    size = room.compared_at_once
    turns = asyncio.Semaphore(AT_A_TIME if room.wide else 1)

    async def read(positions: list[int]) -> None:
        batch = [units[position] for position in positions]
        wanted = terms(" ".join(unit.text for unit in batch))
        rows = []
        for n, unit in enumerate(batch, 1):
            row = {"n": n, "sentence": MARKERS.sub("", unit.text), "cites": sorted(unit.sources)}
            strange = unmatched(unit.text, known)
            rows.append(row | ({"unmatched_figures": strange} if strange else {}))

        def prompt(level: int) -> str:
            texts = {
                str(n): {
                    "title": sources[n - 1].get("title", "")[:200],
                    "date": dated(sources[n - 1]),
                    "text": source_text(sources[n - 1], ledger, wanted, room.compared_text[level]),
                }
                for n in used
            }
            return f"""Sources:
{json.dumps(texts, ensure_ascii=False)}

Sentences:
{json.dumps(rows, ensure_ascii=False)}

Return only this JSON, with one entry per sentence:
{{"readings": [{{"n": 1, "verdict": "stated | partly | absent | open", "found_in": [{used[0] if used else 1}], "added": "", "correction": ""}}]}}"""

        async with turns:
            reply = await ask_json(
                create_llm,
                state,
                PROOF_SYSTEM + (PROOF_WIDE if room.wide else "") + UNTRUSTED_DATA,
                prompt,
                Readings,
                max_tokens=3500,
            )
        for row in reply.readings:
            if 0 < row.n <= len(batch):
                added = plain(row.added)
                if row.verdict == "partly" and (
                    not added or added not in plain(batch[row.n - 1].text)
                ):
                    # An objection that cannot point at its words is not one.
                    row.verdict = "stated"
                row.found_in = [n for n in dict.fromkeys(row.found_in) if n in used]
                result[positions[row.n - 1]] = row

    # Models sometimes skip rows of a long list. Ask once more for those alone.
    for _ in range(2):
        left = [position for position in range(len(units)) if position not in result]
        failures = await asyncio.gather(
            *(read(left[at : at + size]) for at in range(0, len(left), size)),
            return_exceptions=True,
        )
        if not result:
            raise next((f for f in failures if f), ValueError("No sentence was read."))
    return result


def left_without_opening(units: list[Unit], changes: dict[int, str]) -> list[int]:
    """Untouched sentences whose paragraph lost the sentence that opened it."""
    return [
        index
        for index in range(1, len(units))
        if index not in changes
        and changes.get(index - 1) == ""
        and units[index].kind == units[index - 1].kind == "sentence"
        and units[index].line == units[index - 1].line
        and (index == 1 or units[index - 2].line != units[index].line)
        and not POINTING.match(units[index].text)
        and terms(units[index - 1].text) - terms(units[index].text)
    ]


async def name_subjects(
    state: dict, units: list[Unit], changes: dict[int, str], sources: list[dict], ledger: list[dict]
) -> dict[int, str]:
    """Those sentences with their subject named, where the sources state them that way too."""
    left = left_without_opening(units, changes)
    if not left:
        return {}
    rows = [
        {
            "n": n,
            "removed": MARKERS.sub("", units[index - 1].text),
            "after": MARKERS.sub("", units[index].text),
        }
        for n, index in enumerate(left, 1)
    ]

    def prompt(level: int) -> str:
        return f"""{json.dumps(rows, ensure_ascii=False)}

Return only this JSON, with one entry per row:
{{"rows": [{{"n": 1, "after": ""}}]}}"""

    try:
        reply = await ask_json(
            create_llm, state, SUBJECT_SYSTEM + UNTRUSTED_DATA, prompt, Subjects, max_tokens=1500
        )
        named: dict[int, str] = {}
        for row in reply.rows:
            if 0 < row.n <= len(left) and row.after.strip():
                index = left[row.n - 1]
                text = usable_correction(units[index], row.after, sources, ledger)
                # Nothing it said may go missing on the way.
                if text and figures(text) >= figures(units[index].text):
                    named[index] = text
        if not named:
            return {}
        order = list(named)
        check = [Unit(named[i], "sentence", units[i].line, units[i].sources) for i in order]
        verdicts = await read_units(state, check, sources, ledger)
    except Exception as exc:
        logger.error("subject_not_named", error_type=type(exc).__name__)
        return {}
    return {
        index: named[index]
        for position, index in enumerate(order)
        if position in verdicts and verdicts[position].verdict == "stated"
    }


def with_markers(text: str, numbers: set[int]) -> str:
    """A sentence with its markers inside the closing full stop."""
    markers = "".join(f"[{n}]" for n in sorted(numbers))
    text = text.strip()
    if not markers:
        return text
    return f"{text[:-1]} {markers}." if text.endswith(".") else f"{text} {markers}"


def recited(unit: Unit, found_in: list[int]) -> str:
    """The same sentence pointing at the source that states it, when it pointed elsewhere."""
    if unit.kind != "sentence" or not found_in or unit.sources & set(found_in):
        return ""
    return with_markers(MARKERS.sub("", unit.text), set(found_in))


def usable_correction(unit: Unit, text: str, sources: list[dict], ledger: list[dict]) -> str:
    """A correction may only narrow: no new figure, no new source, no new length.

    A figure may come from a passage behind a checked claim. One found elsewhere in the source
    may belong to another comparison, which the words alone do not show.
    """
    text = " ".join(MARKERS.sub("", text).split())
    before = MARKERS.sub("", unit.text)
    cited = {sources[n - 1].get("source_id") for n in unit.sources if 0 < n <= len(sources)}
    known = figures(before).union(
        *(
            figures(entry["passage"])
            for claim in ledger
            for entry in claim.get("evidence", [])
            if entry.get("source_id") in cited and entry.get("stance") != "neutral"
        )
    )
    if not text or unmatched(text, known) or len(text) > len(before) * 1.2 + 20:
        return ""
    if set(YEAR.findall(before)) - set(YEAR.findall(text)) and figures(text):
        # A figure that lost its date reads as today's.
        return ""
    if unit.kind == "row":
        # Cells keep their own markers, so a reworded row cannot be trusted to.
        return ""
    if unit.kind == "heading":
        return text.lstrip("#").strip().rstrip(".")
    return with_markers(text, cited_numbers(unit.text))


def tidy(line: str, before: str) -> str:
    """Mend a line that lost a sentence: spacing, its opening word and its citations."""
    lead = LEAD.match(before)[0]
    body = " ".join(line[len(lead) :].split())
    if not MARKERS.sub("", f" {body}").strip():
        return "\0"
    if before.lstrip().startswith("|"):
        return line
    first = before[len(lead) :].split(" ", 1)[0]
    if not body.startswith(first):
        # "Additionally" has nothing left to add to.
        body = LINKING.sub("", body)
        body = body[:1].upper() + body[1:]
    if cited_numbers(before) and not cited_numbers(body):
        body = with_markers(body, cited_numbers(before))
    return lead + body


def rebuild(
    lines: list[str], units: list[Unit], changes: dict[int, str], stand_ins: dict[int, str]
) -> str:
    """Put corrections in place and take removed text out, leaving no empty shells."""
    original, lines = lines, list(lines)
    for index, new in changes.items():
        unit = units[index]
        if unit.kind == "heading":
            new = new or stand_ins.get(unit.line, "")
            if new:
                lines[unit.line] = lines[unit.line].replace(unit.text, new)
            continue
        lines[unit.line] = lines[unit.line].replace(unit.text, new, 1)
    for number in {units[index].line for index in changes if units[index].kind != "heading"}:
        lines[number] = tidy(lines[number], original[number])
    kept = [line.rstrip() for line in lines if line != "\0"]
    text = "\n".join(kept)
    # A table that lost every row keeps nothing worth showing.
    text = re.sub(
        r"(?m)^[ \t]*\|.*\|[ \t]*\n[ \t]*\|[ \t|:-]+\|[ \t]*(?:\n(?![ \t]*\|)|\Z)", "", text
    )
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def established(ledger: list[dict], sources: list[dict], question: int = 0) -> str:
    """Claims that passed both readings, with their sources; for one sub-question or for all."""
    numbers = {source.get("source_id"): n for n, source in enumerate(sources, 1)}
    rows = []
    for claim in ledger:
        if claim.get("status") != "supported" or (question and claim.get("question") != question):
            continue
        behind = {
            numbers[entry["source_id"]]
            for entry in claim.get("evidence", [])
            if entry.get("stance") == "supports" and entry.get("source_id") in numbers
        }
        if behind:
            markers = "".join(f"[{n}]" for n in sorted(behind))
            rows.append(f"{claim['claim'].rstrip('. ')} {markers}.")
    return " ".join(rows[:3])


def fill_empty_sections(draft: str, fillers: dict[int, str], unsettled: str) -> str:
    """Say what is established where nothing of a section was left, or drop a section nobody asked for."""
    parts = re.split(r"(?m)^(?=## )", draft)
    for position, part in enumerate(parts[1:]):
        heading, _, body = part.partition("\n")
        if not body.strip():
            filler = fillers.get(position)
            parts[position + 1] = "" if filler is None else f"{heading}\n{filler or unsettled}\n\n"
    return "".join(parts).strip()


async def proofread(
    state: dict, draft: str, sources: list[dict], ledger: list[dict], names: Headings
) -> tuple[str, dict]:
    """The draft with unsupported text corrected or removed, and a record of what changed."""
    lines = draft.split("\n")
    units = units_of(lines, names)
    misnamed = []
    for unit in units:
        text = credited_rightly(unit, sources, state.get("language", "en"))
        if text != unit.text:
            lines[unit.line] = lines[unit.line].replace(unit.text, text, 1)
            misnamed.append({"was": MARKERS.sub("", unit.text), "now": MARKERS.sub("", text)})
    if misnamed:
        draft, units = "\n".join(lines), units_of(lines, names)
    record = {"checked": len(units), "complete": False, "changes": misnamed, "recited": 0}
    if not units:
        return draft, record
    await notify({"type": "note", "text": "Comparing each sentence with its sources"})
    try:
        first = await read_units(state, units, sources, ledger)
    except Exception as exc:
        logger.error("proofreading_failed", error_type=type(exc).__name__)
        return draft, record
    record["complete"] = len(first) == len(units)

    changes: dict[int, str] = {}
    moved: dict[int, str] = {}
    for index, unit in enumerate(units):
        if WORKINGS.search(unit.text) and index in first:
            first[index].verdict = "absent"
    for index, reading in first.items():
        if reading.verdict == "stated":
            text = recited(units[index], reading.found_in)
            if text:
                moved[index] = text
        if reading.verdict in ("stated", "open"):
            continue
        partly = reading.verdict == "partly"
        changes[index] = (
            usable_correction(units[index], reading.correction, sources, ledger) if partly else ""
        )
    corrected = [index for index, new in changes.items() if new]
    if corrected:
        # A correction is new writing, so it is read like everything else.
        rewritten = [
            Unit(changes[i], units[i].kind, units[i].line, units[i].sources) for i in corrected
        ]
        try:
            second = await read_units(state, rewritten, sources, ledger)
        except Exception as exc:
            logger.error("correction_not_checked", error_type=type(exc).__name__)
            second = {}
        for position, index in enumerate(corrected):
            if position not in second or second[position].verdict not in ("stated", "open"):
                changes[index] = ""

    # Two sentences cut down to the same fact say it once.
    said = {plain(unit.text) for i, unit in enumerate(units) if i not in changes}
    for index in sorted(i for i, new in changes.items() if new and units[i].kind == "sentence"):
        if plain(changes[index]) in said:
            changes[index] = ""
        said.add(plain(changes[index]))

    for index in range(1, len(units)):
        unit, before = units[index], units[index - 1]
        if (
            unit.kind == before.kind == "sentence"
            and unit.line == before.line
            and POINTING.match(unit.text)
            and (
                changes.get(index - 1) == ""
                # A brief remark on a sentence that lost part of what it said.
                or (index - 1 in changes and len(MARKERS.sub("", unit.text).split()) <= 6)
            )
        ):
            # What it points at is gone, so its reader could not tell what it says.
            changes[index] = ""
            moved.pop(index, None)
    for index, text in (await name_subjects(state, units, changes, sources, ledger)).items():
        changes[index] = text
        moved.pop(index, None)
    record["recited"] = len(moved)
    changes |= moved
    hollow = re.search(r"(?m)^## .*\n\s*(?=## |\Z)", draft)
    if not changes and not hollow:
        return draft, record
    questions = (state.get("contract") or {}).get("must_resolve") or []
    headings = [i for i, line in enumerate(lines) if line.startswith("## ")]
    roles = [names.role(lines[i]) for i in headings]
    # Sections follow the sub-questions, but only a full set shows which is which.
    own = [i for i, role in enumerate(roles) if not role]
    free = capacity(state).wide
    asked = (
        {place: n for n, place in enumerate(own, 1)}
        if len(own) == len(questions) and not free
        else {}
    )
    # A heading that overstates falls back to the question it answers.
    stand_ins = {i: state["query"] for i, line in enumerate(lines) if line.startswith("# ")}
    for place in own:
        words = terms(lines[headings[place]])
        nearest = max(questions, key=lambda q: len(terms(q) & words), default=state["query"])
        stand_ins[headings[place]] = (
            questions[asked[place] - 1] if asked else nearest if free else state["query"]
        )
    fillers = {
        place: established(ledger, sources)
        if role == "opening"
        else established(ledger, sources, asked[place])
        if place in asked
        else ""
        for place, role in enumerate(roles)
        if role not in ("disagree", "strength") and (role or not free)
    }
    text = fill_empty_sections(
        rebuild(lines, units, changes, stand_ins),
        fillers,
        "Bukti yang ditemukan belum menjawab bagian ini."
        if state.get("language") == "id"
        else "The evidence found does not settle this.",
    )
    record["changes"] = misnamed + [
        {
            "was": MARKERS.sub("", units[i].text),
            "now": MARKERS.sub(
                "",
                new or (stand_ins.get(units[i].line, "") if units[i].kind == "heading" else ""),
            ),
        }
        for i, new in sorted(changes.items())
        if i not in moved
    ]
    logger.info("proofread", checked=len(units), changed=len(changes))
    return text, record


def summary(record: dict) -> str:
    """What the reading did, in words for the person."""
    if not record["checked"]:
        return ""
    recited_count = record["recited"]
    if not record["complete"] and not record["changes"] and not recited_count:
        return " The comparison of each sentence with its sources did not finish."
    corrected = sum(bool(change["now"]) for change in record["changes"])
    removed = len(record["changes"]) - corrected
    done = [f"{corrected} corrected"] * bool(corrected) + [f"{removed} removed"] * bool(removed)
    done += [f"{recited_count} given the right citation"] * bool(recited_count)
    text = f" Compared {record['checked']} statements with their sources: "
    text += f"{', '.join(done)}." if done else "all of them hold."
    return text + ("" if record["complete"] else " Some could not be compared.")
