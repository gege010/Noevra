"""Planner: turn a question into sub-questions and searches from three directions."""

from __future__ import annotations

from datetime import date
import re

import structlog

from src.agents.calls import ResearchError, ask_json
from src.agents.capacity import FACT_SEARCHES, capacity, simple
from src.agents.contracts import ResearchPlan
from src.agents.llm_factory import create_llm
from src.agents.reading import terms
from src.agents.state import AgentState

logger = structlog.get_logger()

ENGINES = {"biomedical": "pubmed", "cs_ai": "arxiv", "physics": "arxiv"}

PLANNER_SYSTEM = """You plan literature searches for a careful researcher.

A finding is trustworthy when it holds from more than one direction, so every plan searches three lanes:
- "primary": original studies, official documents and data that establish the effect or fact.
- "independent": replications, reviews, meta-analyses and evaluations by people with no stake in it.
- "counter": null results, criticisms, limitations, harms and conditions where it fails.

Choose an engine for each search:
- "openalex": scholarly work in every discipline. The best general choice.
- "pubmed": medicine, health, psychology and biology.
- "arxiv": computer science, AI, physics and mathematics preprints.
- "crossref": books, humanities and older journal articles.
- "web": official statistics, standards, policy documents, product documentation and recent events.

A question about a rule, a date, a price, a product or an event is answered by documents and recent reports, not by papers. Use "web" for most of its searches and put the current year in at least one. For a "web" search, name in "sites" up to three domains of the bodies that decide, publish or measure the matter, such as eur-lex.europa.eu, who.int or a national statistics office. Leave "sites" empty when you are not sure of the domain.

Say what kind of question it is:
- "fact": one or two authoritative documents settle it, such as a rate, a date, a rule in force, a definition or who holds an office. Nobody needs to weigh studies.
- "evidence": everything else, such as whether something works, how large an effect is, why something happens, or which of two options is better.

Write search queries as 3 to 7 plain keywords, always in English because the indexes are.
Never use quotation marks, AND/OR operators or full sentences: they return nothing."""


# For models that know their field well enough to look for particular work.
PLANNER_WIDE = """

Plan as a specialist would:
- Ask sub-questions whose answers decide the main question: the size and direction of the effect, for whom and under what conditions it holds, how it compares with the real alternative, and how good the evidence is. Do not split the question into rewordings of itself.
- Use the vocabulary of the field, including the names of outcomes, methods and standard terms that papers use in titles.
- When you know of a landmark trial, dataset, meta-analysis or critique, give one search to its distinctive title words. The search decides whether it exists; never state its results.
- Make every search find something the others would miss."""


PLANNER_STEPS = """

Sub-questions that help: how large the effect is and in which direction; for whom and under what conditions it holds; how good the evidence is. Keep to the population the question is about. Do not ask about animals or laboratory work unless the question does."""


def fallback_vectors(state: AgentState, count: int) -> list[dict]:
    # The indexes match words, so a whole sentence finds little.
    words = [w for w in re.findall(r"[\w-]+", state["query"]) if terms(w)]
    query = " ".join(words[:8]) or state["query"][:200]
    scholarly = ENGINES.get(state.get("domain_focus", "general"), "openalex")
    rows = [
        ("primary", "Original evidence", query, scholarly),
        ("independent", "Reviews and replications", f"{query} systematic review", "openalex"),
        ("counter", "Limits and contrary results", f"{query} no effect", "openalex"),
        ("independent", "Comparative evaluations", f"{query} trial", "crossref"),
        ("primary", "Reports and official data", query, "web"),
    ]
    return [
        {
            "lane": lane,
            "title": title,
            "search_query": search,
            "target_engine": engine,
            "rationale": "",
        }
        for lane, title, search, engine in rows[: max(3, count)]
    ]


async def planner_node(state: AgentState) -> dict:
    today = date.today().isoformat()
    vectors, contract = list(state.get("plan") or []), dict(state.get("contract") or {})
    approved = bool(vectors)
    if not approved:
        room = capacity(state)
        count = room.searches.get(state.get("depth", "standard"), 5)
        guidance = state.get("guidance", "")
        prompt = f"""Question: {state["query"]}
{f"What the researcher asked you to check: {guidance}" if guidance else ""}
Today: {today}
Field: {state.get("domain_focus", "general")}
Write titles, questions and scope in: {"Bahasa Indonesia" if state.get("language") == "id" else "English"}

Plan exactly {count} searches, with at least one in each lane.
Name 2 to {4 if state.get("depth") != "deep" else 5} sub-questions that together answer the question. Each must be answerable from published evidence.
{"" if state.get("depth") == "deep" else f'For a "fact", plan exactly {FACT_SEARCHES} searches instead: the official document, a second body or report that confirms it, and any later change or exception. Name 1 or 2 sub-questions, no wider than what was asked.'}

Return only this JSON:
{{
  "contract": {{
    "question": "the question, restated precisely",
    "kind": "fact | evidence",
    "as_of": "{today}",
    "scope": "one sentence: what is covered and what is left out",
    "must_resolve": ["sub-question", "sub-question"]
  }},
  "vectors": [
    {{"lane": "primary", "title": "short title", "search_query": "three to seven keywords", "target_engine": "openalex", "rationale": "what this search would show", "sites": []}}
  ]
}}"""
        try:
            plan = await ask_json(
                create_llm,
                state,
                PLANNER_SYSTEM + (PLANNER_WIDE if room.wide else PLANNER_STEPS),
                prompt,
                ResearchPlan,
                max_tokens=2500,
            )
            vectors = [vector.model_dump() for vector in plan.vectors]
            contract = plan.contract.model_dump(mode="json") if plan.contract else {}
        except ResearchError:
            raise
        except Exception as exc:
            logger.error("planner_structured_output_failed", error_type=type(exc).__name__)
            vectors = fallback_vectors(state, count)
        if simple({**state, "contract": contract}):
            contract["must_resolve"] = contract["must_resolve"][:2]
            # One search from each lane.
            vectors = list({v["lane"]: v for v in reversed(vectors)}.values())[::-1]
        missing = {"primary", "independent", "counter"} - {v["lane"] for v in vectors}
        vectors += [
            v for v in fallback_vectors(state, 3) if v["lane"] in missing and len(vectors) < 12
        ]
    contract = {
        "scope": "",
        "kind": "evidence",
        **contract,
        "question": state["query"],
        "as_of": today,
    }
    contract["must_resolve"] = contract.get("must_resolve") or [state["query"]]

    lanes = {v["lane"] for v in vectors}
    logger.info("planner_done", job_id=state.get("job_id"), tasks_count=len(vectors))
    return {
        "contract": contract,
        "plan": vectors,
        "status": "researching",
        "step_logs": state.get("step_logs", [])
        + [
            {
                "node": "planner",
                "title": "Using your plan" if approved else "Planned the search",
                "detail": f"{len(contract['must_resolve'])} sub-questions, {len(vectors)} searches in {len(lanes)} lanes.",
                "contract": contract,
                "vectors": vectors,
            }
        ],
    }
