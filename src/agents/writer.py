"""Writer: answer the question using only what the ledger establishes."""

from __future__ import annotations

import json
import re

import structlog

from src.agents.calls import ResearchError, ask, message_text, truncated
from src.agents.evidence import UNTRUSTED_DATA
from src.agents.llm_factory import create_llm
from src.agents.proofread import Headings, proofread, summary
from src.agents.references import cited_numbers, format_reference, normalise_citations
from src.agents.state import AgentState

logger = structlog.get_logger()

LENGTHS = {"quick": "350 to 550", "standard": "800 to 1,300", "deep": "1,500 to 2,400"}
OUTPUT_TOKENS = {"quick": 3000, "standard": 4000, "deep": 6500}
QUOTE_LIMITS = (420, 260, 150)

WRITER_SYSTEM = """You write research reports for a reader who will act on them and check them.

Rules:
1. Answer first. The opening section answers the question in two to four sentences, with how sure the evidence allows you to be.
2. State only what the claim ledger establishes. End every factual sentence with the source numbers behind it, as separate markers: [2][5].
3. Give the finding, its size, the population or setting, and the kind of study, when the ledger has them.
   Name the place and population only as that source's own passage or title gives them.
4. Where a claim is contested, present both sides, cite both, and say what might explain the difference.
5. Say plainly what the evidence does not settle. An unverified or stale claim is not a finding: never report it, cite it or give its numbers, and mention its subject only as an open question.
6. Use a table only when it compares three or more studies or options on the same terms.
7. Plain, exact prose in short paragraphs. No hype, no filler, no remarks about the report itself, no bibliography.
8. The reader never sees the ledger. Do not mention it, its statuses or its codes."""


def told(claim: dict) -> str | None:
    """An unconfirmed claim may name what is open, but its figures must never reach the report."""
    text = claim.get("claim") or ""
    settled = claim.get("status") in ("supported", "contested")
    return text if settled or not re.search(r"\d", text) else None


def ledger_view(ledger: list[dict], numbers: dict[str, int], limit: int) -> list[dict]:
    return [
        {
            "claim": told(claim),
            "status": claim.get("status", "unverified"),
            "sub_question": claim.get("question") or None,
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
    view = ledger_view(ledger, numbers, QUOTE_LIMITS[0])
    allowed = {p["source"] for claim in view for p in claim["passages"]}
    questions = contract.get("must_resolve") or []
    revision = state.get("gap_analysis") if state.get("revision_count") else None
    opening = "Jawaban" if indonesian else "Answer"
    disagree = "Di mana sumber berbeda" if indonesian else "Where sources disagree"
    remaining = "Yang belum terjawab" if indonesian else "What remains open"

    def prompt(level: int) -> str:
        listed = sorted(allowed) or list(references)
        records = "\n".join(f"[{i}] {references[i]}" for i in listed)
        return f"""Question: {state["query"]}
Length: {LENGTHS.get(depth, LENGTHS["standard"])} words. Shorter is right when the evidence is thin.
Language: {"Bahasa Indonesia, formal and natural" if indonesian else "English"}
{f"The researcher asked you to cover: {state['guidance']}" if state.get("guidance") else ""}

Structure, as Markdown:
# a title that states the finding
## {opening}   (cite the source numbers here too)
then one ## section for each sub-question, with a heading that says what was found:
{chr(10).join(f"- {q}" for q in questions) or "- the question itself"}
## {disagree}   (only if a claim is contested)
## {remaining}

Claim ledger:
{json.dumps(ledger_view(ledger, numbers, QUOTE_LIMITS[level]), ensure_ascii=False)}

Coverage of sub-questions: {json.dumps([{"question": row.get("question"), "status": row.get("status")} for row in state.get("coverage", [])], ensure_ascii=False)}

{len(references)} retrieved source records; metadata is not claim verification. Citable numbers:
{records}
{f"An earlier draft was reviewed. Fix this: {revision}" if revision else ""}"""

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
        read, proof = await proofread(
            state, draft, sources, ledger, Headings(opening, disagree, remaining)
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


async def compose(state: AgentState, prompt, numbers: dict[str, int]) -> str:
    try:
        response = await ask(
            create_llm,
            state,
            WRITER_SYSTEM + UNTRUSTED_DATA,
            prompt,
            temperature=0.2,
            max_tokens=OUTPUT_TOKENS.get(state.get("depth", "standard"), 4000),
        )
    except ResearchError:
        raise
    except Exception as exc:
        logger.error("writer_invocation_failed", error_type=type(exc).__name__)
        raise ResearchError("The writing model did not complete the report.") from None
    if truncated(response):
        raise ResearchError("The model stopped before finishing the report. Choose a lower depth.")
    draft = without_codes(normalise_citations(message_text(response.content)), numbers)
    # One level of sections, separated by their headings alone.
    draft = re.sub(r"(?m)^#{3,}(?=\s)", "##", draft)
    draft = re.sub(r"(?m)^\s*(?:-{3,}|\*{3,}|_{3,})\s*$\n?", "", draft)
    # The reference list is generated from records, so any model-written one is dropped.
    draft = re.split(
        r"(?im)^(?:#{1,6}|\*\*)\s*(?:\d+\.?\s*)?(?:references|daftar pustaka|referensi|bibliography)\b.*$",
        draft,
    )[0].strip()
    if not draft:
        raise ResearchError("The writing model returned an empty report.")
    return draft
