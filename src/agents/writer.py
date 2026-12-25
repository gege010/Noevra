"""Writer: answer the question using only what the ledger establishes."""

from __future__ import annotations

import json
import re

import structlog

from src.agents.calls import ResearchError, ask, message_text, truncated
from src.agents.capacity import FACT_LENGTH, capacity, effort, simple
from src.agents.evidence import UNTRUSTED_DATA, dated
from src.agents.llm_factory import create_llm
from src.agents.proofread import Headings, proofread, summary
from src.agents.references import (
    cited_numbers,
    format_reference,
    name_studies,
    normalise_citations,
)
from src.agents.state import AgentState

logger = structlog.get_logger()

OUTPUT_TOKENS = {"quick": 3000, "standard": 4000, "deep": 6500}

WRITER_SYSTEM = """You write research reports for a reader who will act on them and check them.

Rules:
1. Answer first. The opening section answers the question in two to four sentences, with how sure the evidence allows you to be.
2. State only what the claim ledger establishes. End every factual sentence with the source numbers behind it, as separate markers: [2][5].
3. Keep each study's comparison group as its passage names it. A study against usual habits, a placebo or no treatment does not answer a question about another alternative; say so. Every sentence with a result names what was tested, so that it can be read alone.
   Give the finding, its size, the population or setting, and the kind of study, when the ledger has them.
   Name the place and population only as that source's own passage or title gives them.
4. Where a claim is contested, present both sides, cite both, and say what might explain the difference.
5. Say plainly what the evidence does not settle. An unverified or stale claim is not a finding: never report it, cite it or give its numbers, and mention its subject only as an open question.
6. Use a table only when it compares three or more studies or options on the same terms.
7. Plain, exact prose in short paragraphs, not bullet points or labels such as "Conclusion:". No hype, no filler, no remarks about the report itself, no bibliography.
8. The reader never sees the ledger. Do not mention it, its statuses or its codes.
9. "certainty" was judged by fixed criteria. Never sound surer than it: high allows a plain statement, moderate "probably", low "may", very low "it is very uncertain whether". Where it matters to the answer, say what lowers it, from "why_not_higher".
10. "independent_sources" counts sources with data of their own. Never present sources beyond that number as separate confirmation."""


# Craft for models that can carry a long argument.
WRITER_WIDE = """

Write as the lead author of a review that specialists will read closely and someone will act on. What sets such work apart:

Argument
- Reason across studies. A paragraph makes one point and brings together whatever bears on it; never give each paper its own paragraph in turn.
- Weigh, do not count. Say which study bears most directly on the question and why: its design, comparison, size, duration and outcome. Let that decide what you conclude when results pull apart.
- Give each key result once, in full: the size with its interval, against what or per what change in the exposure, in whom, after how long. Then say what it means for the question.
- Keep apart what readers confuse: no evidence of a difference and evidence of no difference; an association and an effect; a statistical and a practical difference; the outcome measured and the outcome asked about.
- Before you write, find the result in the ledger that most threatens your answer, and the longest or largest direct test. Both belong in the report, whichever way they point.
- When studies disagree, look for the reason in their populations, comparisons, doses, durations and measures, and say whether it is shown or only plausible.
- Reviews that pool the same trials are not separate confirmations.

Use of the material
- Findings come only from the claim ledger. "Studies" gives the studies' own words about how they were done: use it to describe and weigh them, never as a new finding.
- A judgement of yours, such as calling evidence weak, must rest on facts stated beside it.

Prose
- Open with the answer itself, not with background. A reader who stops there knows what is true, how sure it is and the main reason for doubt.
- Lead each paragraph with its point. Prefer concrete subjects and active verbs. Vary the length of sentences. Explain a technical term in a few words when it first appears.
- Write impersonally: no "I", "we" or "me", and nothing about what was available, retrieved or read. Never write that a study did not report, give or measure something unless its own words say so: you may hold only part of it. Leave a missing detail out.
- Introduce a study before you refer back to it, and refer to it by what it is ("the 28-trial meta-analysis"), not by its year alone.
- Before a comparison of studies, state the results being compared.
- State a limitation once, where it matters most. Be confident where the evidence is strong and specific about doubt where it is not; do not hedge every sentence.
- No signposting ("it is important to note", "overall", "in conclusion"), no rhetorical questions, no repetition of the answer at the end of sections."""


# The same aims in fewer words, for models that lose the thread of long instructions.
WRITER_STEPS = """

How to write it well:
- Each paragraph makes one point and brings together the studies that bear on it. Do not go through the papers one by one.
- Give the most direct and strongest study first, and say what kind of study it is, how large and how long, using "Studies".
- With every number say what was compared with what, and in whom.
- Report the result that argues most strongly against your answer.
- "No difference was found" does not mean "they are the same". An association is not an effect.
- Never write that a study "did not report" something: you may hold only part of it.
- Never write "source 3" or "the same source"; name the study by what it is. No "I" or "we"."""


def left_out(ledger: list[dict], cited: set[int]) -> list[str]:
    """Established findings whose sources the draft never cites, so an omission is a choice."""
    return [
        claim["claim"]
        for claim in ledger
        if claim["passages"] and not {p["source"] for p in claim["passages"]} & cited
    ]


def studies_view(sources: list[dict], used: set[int]) -> str:
    """How the studies were done, in their own words."""
    rows = {
        str(n): {
            "title": source.get("title", "")[:250],
            "date": dated(source),
            "read": source.get("read", ""),
            "in_its_words": source.get("details") or [],
        }
        for n, source in enumerate(sources, 1)
        if n in used
    }
    return "Studies:\n" + json.dumps(rows, ensure_ascii=False)


def without_references(draft: str) -> str:
    return re.split(r"(?m)^## (?:References|Daftar pustaka)\s*$", draft)[0].strip()


# A remark to whoever asked for the draft, about the draft: "Note on the revision: I kept ...".
ASIDE = re.compile(
    r"(?im)^[ \t>*_(\[]*(?:(?:(?:revision|revised|editor'?s|drafting|author'?s|writer'?s) notes?\b"
    r"|notes? (?:on|about|to|for|regarding) (?:the |this |my )?(?:revis|draft|edit|review|chang|report))"
    r"|catatan (?:revisi|perbaikan|penulis|untuk (?:peninjau|editor)|tentang revisi)"
    r"|(?:changes|corrections|revisions) (?:made|in this)\b"
    r"|(?:here is|this is|below is|berikut(?: ini)?(?: adalah)?) (?:the |my |a )?(?:revis|draf|laporan yang)"
    r"|i(?:'ve| have)? (?:revis|correct|remov|kept|chang|added|rewr|fixed)).*(?:\n(?![ \t]*\n|#).*)*\n?"
)


def told(claim: dict) -> str | None:
    """An unconfirmed claim may name what is open, but its figures must never reach the report."""
    text = claim.get("claim") or ""
    settled = claim.get("status") in ("supported", "contested")
    return text if settled or not re.search(r"\d", text) else None


def certainty_view(claim: dict) -> dict:
    """How sure an established claim is and why it is not surer."""
    if claim.get("status") not in ("supported", "contested") or "independent" not in claim:
        return {}
    judged = claim.get("certainty") or {}
    reasons = [f"{c['domain']}: {c['why']}" for c in judged.get("concerns") or []]
    return {
        "independent_sources": claim["independent"],
        **({"certainty": judged["level"]} if judged.get("level") else {}),
        **(
            {"why_not_higher": reasons + judged.get("limits", [])}
            if judged.get("level") not in (None, "", "high")
            else {}
        ),
    }


def ledger_view(ledger: list[dict], numbers: dict[str, int], limit: int) -> list[dict]:
    return [
        {
            "claim": told(claim),
            "status": claim.get("status", "unverified"),
            "sub_question": claim.get("question") or None,
            **certainty_view(claim),
            "passages": [
                {
                    "source": numbers[e["source_id"]],
                    "stance": e["stance"],
                    "quote": e.get("passage", "")[:limit],
                }
                for e in claim.get("evidence", [])
                if e.get("stance") in ("supports", "weakens") and e.get("source_id") in numbers
            ]
            if claim.get("status") in ("supported", "contested")
            else [],
            "open_question": claim.get("open_question") or None,
            "caveats": claim.get("methodological_caveats") or None,
        }
        for claim in ledger
    ]


def without_codes(draft: str, numbers: dict[str, int] | None = None) -> str:
    """Working identifiers mean nothing to a reader: a source's becomes its citation, a claim's goes."""
    code = r"[CS][-‐‑‒–]\d{2,3}"

    def cite(match: re.Match) -> str:
        found = [f"{kind}-{digits}" for kind, digits in re.findall(r"([CS]).(\d{2,3})", match[0])]
        cited = "".join(f"[{(numbers or {})[name]}]" for name in found if name in (numbers or {}))
        return f" {cited}" if cited else ""

    group = rf"[ \t]*[\[(]\s*{code}(?:\s*[,;]\s*{code})*\s*[\])]"
    draft = re.sub(group, cite, draft)
    return re.sub(rf"[ \t]*\b{code}\b", cite, draft)


def opening_problem(draft: str) -> str:
    """Many readers stop after the answer, so it must be checkable by itself."""
    opening = re.split(r"(?m)^##\s", draft)[1:2] or [draft]
    if cited_numbers(opening[0]):
        return ""
    return "Its opening answer cites no sources. Keep the text and add [n] markers there too."


def citation_problem(draft: str, allowed: set[int], ledger: list[dict]) -> str:
    """Why a draft cannot be published, in words the model can act on."""
    cited = cited_numbers(draft)
    if not cited:
        return "It cites no sources. Add [n] markers to every factual sentence."
    if cited - allowed:
        wrong = ", ".join(map(str, sorted(cited - allowed)))
        return f"It cites {wrong}, which support nothing in the ledger. Only use {sorted(allowed)}."
    for claim in ledger:
        if claim["status"] != "contested":
            continue
        sides = {
            stance: {p["source"] for p in claim["passages"] if p["stance"] == stance}
            for stance in ("supports", "weakens")
        }
        used = [bool(numbers & cited) for numbers in sides.values()]
        if any(used) and not all(used):
            text = claim["claim"]
            return f"It reports only one side of a contested claim: {text} Cite both sides."
    return ""


async def writer_node(state: AgentState) -> dict:
    sources = state.get("sources", [])
    ledger = state.get("evidence_matrix", [])
    contract = state.get("contract") or {}
    depth, indonesian = state.get("depth", "standard"), state.get("language") == "id"
    numbers = {source.get("source_id"): i for i, source in enumerate(sources, 1)}
    references = {
        i: format_reference(source, state.get("citation_style", "ieee"))
        for i, source in enumerate(sources, 1)
    }
    room = capacity(state)
    view = ledger_view(ledger, numbers, room.quotes[0])
    allowed = {p["source"] for claim in view for p in claim["passages"]}
    questions = contract.get("must_resolve") or []
    revision = state.get("gap_analysis") if state.get("revision_count") else None
    opening = "Jawaban" if indonesian else "Answer"
    disagree = "Di mana sumber berbeda" if indonesian else "Where sources disagree"
    remaining = "Yang belum terjawab" if indonesian else "What remains open"
    strength = (
        "Seberapa kuat buktinya" if indonesian else "How strong the evidence is"
    ) * room.wide
    brief = simple(state)
    if brief:
        strength = ""
    earlier = without_references(state.get("draft", "")) if revision else ""
    asked = "\n".join(f"- {q}" for q in questions) or "- the question itself"
    sections = (
        f"""then ## sections that build the argument, each with a heading that states what was found. Between them they must settle, or say what is known about, every sub-question:
{asked}
## {strength}   (what the conclusion rests on, and what most limits it)"""
        if room.wide and not brief
        else f"""then one ## section for each sub-question, with a heading that says what was found:
{asked}"""
    )

    def prompt(level: int) -> str:
        listed = sorted(allowed) or list(references)
        length = FACT_LENGTH if brief else room.lengths.get(depth, room.lengths["standard"])
        records = "\n".join(f"[{i}] {references[i]}" for i in listed)
        studies = studies_view(sources, set(listed))
        return f"""Question: {state["query"]}
Today: {contract.get("as_of") or ""}. Say what holds now, and give the date of anything that may change. If the question asks for the latest state, open with the most recent one in the ledger.
Length: {length} words. Shorter is right when the evidence is thin.
Language: {"Bahasa Indonesia, formal and natural" if indonesian else "English"}
{f"The researcher asked you to cover: {state['guidance']}" if state.get("guidance") else ""}

Structure, as Markdown:
# a title that states the finding
## {opening}   (cite the source numbers here too)
{f"{chr(10)}This question has a plain answer. Give it in full here: the fact, its date, whose decision or figure it is, and any exception the reader could trip over. Add no other section but the next two, and leave each out unless it is needed." if brief else sections}
## {disagree}   (only if a claim is contested)
## {remaining}

Claim ledger:
{json.dumps(ledger_view(ledger, numbers, room.quotes[level]), ensure_ascii=False)}
{studies}

Coverage of sub-questions: {json.dumps([{"question": row.get("question"), "status": row.get("status")} for row in state.get("coverage", [])], ensure_ascii=False)}

{len(references)} retrieved source records; metadata is not claim verification. Citable numbers:
{records}
{f"An earlier draft was reviewed. Fix this: {revision}" if revision else ""}
{f"Revise the earlier draft: repair every fault named above, keep what was not faulted, and return the whole report and nothing else: no note about what you changed or could not check. Earlier draft:{chr(10)}{earlier}" if earlier else ""}"""

    draft, problem = "", ""
    if allowed or not state.get("verification_report"):
        for attempt in range(2):
            note = f"\n\nYour previous draft was rejected. {problem}" if problem else ""
            usable = draft if problem and not citation_problem(draft, allowed, view) else ""
            try:
                draft = await compose(state, lambda level: prompt(level) + note, numbers)
            except RuntimeError:
                if not allowed:
                    raise
                # Keep matched passages when synthesis times out or is rate limited.
                draft, problem = usable, "" if usable else "The writing step did not finish."
                break
            problem = citation_problem(draft, allowed, view)
            if problem and usable:
                draft, problem = usable, ""
            elif not problem and not attempt:
                problem = opening_problem(draft)
            if not problem:
                break
    proof = None
    if draft and not problem and allowed:
        draft = name_studies(draft, sources, state.get("language", "en"))
        read, proof = await proofread(
            state, draft, sources, ledger, Headings(opening, disagree, remaining, strength)
        )
        if cited_numbers(read):
            draft = read
        else:
            problem = "No cited sentence held up against its sources."
    fallback = bool(problem) or not draft
    if fallback:
        draft = evidence_only(state, view, indonesian)
    cited = sorted(cited_numbers(draft))
    if cited:
        draft += "\n\n## " + ("Daftar pustaka" if indonesian else "References")
        draft += "\n\n" + "\n\n".join(f"[{i}] {references[i]}" for i in cited if i in references)

    words = len(draft.split())
    logger.info("writer_completed", job_id=state.get("job_id"), words=words)
    return {
        "draft": draft,
        "status": "reviewing",
        "step_logs": state.get("step_logs", [])
        + [
            {
                "node": "writer",
                "title": "Set out the evidence without a synthesis" if fallback else "Wrote report",
                "detail": problem or "No claim could be matched to a source passage."
                if fallback
                else f"{words:,} words citing {len(cited)} sources."
                + (summary(proof) if proof else ""),
                "word_count": words,
                "citations_indexed": len(cited),
                "evidence_only": fallback,
                "proofread": proof,
            }
        ],
    }


def evidence_only(state: AgentState, ledger: list[dict], indonesian: bool) -> str:
    """What was found, in the sources' words, when no trustworthy synthesis exists."""
    matched = [claim for claim in ledger if claim["passages"]]
    if indonesian:
        draft = "# Bukti terbatas\n\n" + (
            "Sintesis otomatis tidak lolos pemeriksaan sitasi. Berikut kutipan yang cocok dengan sumbernya, untuk Anda nilai sendiri."
            if matched
            else "Tidak ada sumber yang ditemukan memuat bukti langsung untuk pertanyaan ini. Coba pertanyaan yang lebih sempit atau tambah jenis sumber."
        )
    else:
        draft = "# Limited evidence\n\n" + (
            "The automated synthesis did not pass its citation check. These are the passages that match their sources, for you to weigh."
            if matched
            else "No retrieved source contains direct evidence on this question. Try a narrower question or allow more source types."
        )
    for claim in matched:
        draft += "\n\n## " + re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", str(claim["claim"]))
        for passage in claim["passages"]:
            quote = re.sub(r"([^\w\s])", r"\\\1", " ".join(passage["quote"].split()))
            stance = {
                "supports": "Mendukung" if indonesian else "Supports",
                "weakens": "Melemahkan" if indonesian else "Weakens",
            }[passage["stance"]]
            draft += f"\n\n> {stance} [{passage['source']}]: {quote}"
    return draft


def placed(match: re.Match) -> str:
    """Markers written after a full stop, moved inside it."""
    markers = "".join(re.findall(r"\[\d{1,3}\]", match[1]))
    space = " " if match[1] != match[1].rstrip() else ""
    return f" {markers}.{space}"


async def compose(state: AgentState, prompt, numbers: dict[str, int]) -> str:
    try:
        response = await ask(
            create_llm,
            state,
            WRITER_SYSTEM
            + (WRITER_WIDE if capacity(state).wide else WRITER_STEPS)
            + UNTRUSTED_DATA,
            prompt,
            temperature=0.2,
            max_tokens=OUTPUT_TOKENS.get(state.get("depth", "standard"), 4000),
            effort=effort(state, demanding=True),
        )
    except ResearchError:
        raise
    except Exception as exc:
        logger.error("writer_invocation_failed", error_type=type(exc).__name__)
        raise ResearchError("The writing model did not complete the report.") from None
    if truncated(response):
        raise ResearchError("The model stopped before finishing the report. Choose a lower depth.")
    draft = without_codes(normalise_citations(message_text(response.content)), numbers)
    # A marker without a number cites nothing.
    draft = re.sub(r"[ \t]*\[\s*\](?!\()", "", draft)
    # Markers belong to the sentence they follow, once each.
    draft = re.sub(r"(\[\d{1,3}\])(?:\s*\1)+", r"\1", draft)
    draft = re.sub(r"\.[ \t]*((?:\[\d{1,3}\][ \t]*)+)(?=\s|$)(?!\()", placed, draft)
    # One level of sections, separated by their headings alone.
    draft = re.sub(r"(?m)^#{3,}(?=\s)", "##", draft)
    draft = re.sub(r"(?m)^\s*(?:-{3,}|\*{3,}|_{3,})\s*$\n?", "", draft)
    draft = ASIDE.sub("", draft)
    # The reference list is generated from records, so any model-written one is dropped.
    draft = re.split(
        r"(?im)^(?:#{1,6}|\*\*)\s*(?:\d+\.?\s*)?(?:references|daftar pustaka|referensi|bibliography)\b.*$",
        draft,
    )[0].strip()
    if not draft:
        raise ResearchError("The writing model returned an empty report.")
    return draft
