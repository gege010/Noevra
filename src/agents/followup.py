"""Answer a question about a finished report from its own sources, under the same rules."""

from __future__ import annotations

import asyncio
import json

import structlog
from pydantic import BaseModel, Field

from src.agents.calls import ask_json
from src.agents.capacity import capacity
from src.agents.evidence import UNTRUSTED_DATA, dated, has_text
from src.agents.llm_factory import create_llm
from src.agents.proofread import Headings, proofread, source_text
from src.agents.reading import terms
from src.agents.references import cited_numbers, name_studies, normalise_citations
from src.agents.researcher import read_sources
from src.agents.writer import without_references

logger = structlog.get_logger()

REOPENED = 6
REMEMBERED = 4

FOLLOW_UP_SYSTEM = """You answer a reader's question about a finished research report, using only the texts of its sources.

Rules:
1. Answer the question itself in the first sentence, then give what it rests on. Two to six sentences, or a short table when the reader asks for a comparison.
2. State only what the texts say. End every factual sentence with its source numbers as separate markers: [2][5]. Never use a number that is not listed.
3. Keep each study's comparison, population and figures as its text gives them. Say when sources disagree.
4. The report is there to show what the reader has seen. It is not a source.
5. If the texts do not answer the question, set "covered" to false, say in one sentence what is missing, and add whatever related thing the texts do establish. Never fill the gap from memory.
6. Plain, exact prose. No "I" or "we", no remarks about the texts you were given."""


class Reply(BaseModel):
    answer: str = Field(min_length=1)
    covered: bool = True


def nearest(sources: list[dict], ledger: list[dict], question: str) -> list[int]:
    """Positions of the sources whose words lie closest to the question, best first."""
    wanted = terms(question)

    def closeness(source: dict) -> tuple[int, int]:
        quotes = [
            f"{claim.get('claim', '')} {entry.get('passage', '')}"
            for claim in ledger
            for entry in claim.get("evidence") or []
            if entry.get("source_id") == source.get("source_id")
        ]
        text = f"{source.get('title', '')} {source.get('passage') or source.get('snippet') or ''}"
        return len(wanted & terms(f"{text} {' '.join(quotes)}")), len(quotes)

    return sorted(range(len(sources)), key=lambda i: closeness(sources[i]), reverse=True)


async def answer_question(
    state: dict, question: str, report: str, sources: list[dict], ledger: list[dict], asked: list
) -> dict:
    """The answer, whether the sources cover the question, and whether it was checked."""
    room = capacity(state)
    sources = [dict(source) for source in sources]
    order = nearest(sources, ledger, f"{question} {state['query']}")
    order = [i for i in order if has_text(sources[i])][: 14 if room.wide else REOPENED]
    # Reports keep only the passages they used, so the papers are opened again for this question.
    reopened = [sources[i] for i in order[:REOPENED]]
    try:
        await asyncio.wait_for(read_sources(reopened, question, REOPENED, room), timeout=30)
    except asyncio.TimeoutError:
        logger.info("follow_up_reading_cut_short")
    wanted = terms(question)
    earlier = [
        {"question": row["question"], "answer": row["answer"]} for row in asked[-REMEMBERED:]
    ]

    def prompt(level: int) -> str:
        texts = {
            str(i + 1): {
                "title": sources[i].get("title", "")[:250],
                "date": dated(sources[i]),
                "text": source_text(sources[i], ledger, wanted, room.compared_text[level]),
            }
            for i in order
        }
        return f"""Question the report answered: {state["query"]}

Report:
{without_references(report)[: room.draft_text[level]]}

{f"Asked before: {json.dumps(earlier, ensure_ascii=False)}" if earlier else ""}

Sources:
{json.dumps(texts, ensure_ascii=False)}

The reader asks: {question}

Answer in the language of the reader's question. Return only this JSON:
{{"answer": "Markdown with [n] markers", "covered": true}}"""

    reply = await ask_json(
        create_llm, state, FOLLOW_UP_SYSTEM + UNTRUSTED_DATA, prompt, Reply, max_tokens=2000
    )
    draft = normalise_citations(reply.answer).strip()
    if cited_numbers(draft) - {i + 1 for i in order} or not cited_numbers(draft):
        # Without a real source behind it, it is not an answer this report can give.
        reply.covered = False
        if cited_numbers(draft):
            draft = ""
    checked, changes = True, []
    if cited_numbers(draft):
        draft = name_studies(draft, sources, state.get("language", "en"))
        read, record = await proofread(state, draft, sources, ledger, Headings("", "", ""))
        checked, changes = record["complete"], record["changes"]
        draft = read if cited_numbers(read) else ""
        reply.covered = reply.covered and bool(draft)
    return {"answer": draft, "covered": reply.covered, "checked": checked, "changes": changes}
