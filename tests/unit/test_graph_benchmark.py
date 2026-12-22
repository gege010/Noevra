"""Offline graph benchmark. Run pytest -s."""

import asyncio
import json
import time
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from src.agents.state import default_state
from src.agents.supervisor import build_supervisor_graph

CASES = {
    "What is photosynthesis?": ("Plants convert light energy into chemical energy.", None),
    "Is Java faster?": ("Published in Computing (2025). DOI: x", None),
    "Compare wind costs and explain uncertainty": (
        "Costs fell in region A.",
        "Costs rose in region B.",
    ),
    "Ocean salinity trend": ("Salinity increased offshore.", "timeout"),
    "Solar cells": ("Solar cells convert light to electricity.", None),
    "Missing archive": (None, "timeout"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("query", CASES)
async def test_graph_benchmark(query):
    first, second = CASES[query]
    calls = []
    models = []
    vectors = [
        dict(lane=lane, title=lane, search_query=query, target_engine=engine)
        for lane, engine in (
            ("primary", "crossref"),
            ("independent", "crossref"),
            ("counter", "arxiv"),
        )
    ]

    def search(engine):
        async def run(q, max_results):
            calls.append(engine)
            await asyncio.sleep(0.01)
            value = first if engine == "crossref" else second
            if value == "timeout":
                raise TimeoutError
            return (
                [dict(title=engine, url=f"https://{engine}.org/test", snippet=value)]
                if value
                else []
            )

        return run

    conflict = second and second != "timeout"
    evidence = [dict(source_id="S-01", passage=first, stance="supports")]
    if conflict:
        evidence.append(dict(source_id="S-02", passage=second, stance="weakens"))
    claim = "Java is faster." if query.startswith("Is") else first
    outputs = dict(
        planner=dict(vectors=vectors),
        verifier=dict(evidence_ledger=[dict(claim=claim, status="supported", evidence=evidence)]),
        writer=f"{claim} [1]. Invented [99]. " + "Discussion. " * 205,
        reviewer=dict(overall_score=9, verdict="ACCEPTED"),
    )

    if query == "Solar cells":
        outputs["writer"] = f"{claim} [1]. " + "Discussion. " * 205

    def model(stage):
        async def invoke(messages):
            models.append(stage)
            result = outputs[stage]
            return SimpleNamespace(
                content=result if isinstance(result, str) else json.dumps(result),
                response_metadata={},
            )

        return SimpleNamespace(ainvoke=invoke)

    with ExitStack() as stack:
        for stage in outputs:
            stack.enter_context(patch(f"src.agents.{stage}.create_llm", return_value=model(stage)))
        for engine in ("crossref", "arxiv"):
            stack.enter_context(patch(f"src.agents.researcher.{engine}_search", new=search(engine)))
        graph = build_supervisor_graph()
        start = time.perf_counter()
        try:
            result = await graph.ainvoke(default_state(query, "fixture", max_iterations=1))
        except RuntimeError as exc:
            assert first is None and "No usable" in str(exc)
            result = {}
        draft = result.get("draft", "")
        status = (result.get("evidence_matrix") or [{}])[0].get("status")
        print(
            "BENCH",
            query,
            len(calls),
            len(models),
            round(1000 * (time.perf_counter() - start), 1),
            status,
            "[99]" in draft,
            "[1]" in draft,
            "[2]" in draft,
            result.get("review_critique", {}).get("verdict"),
        )

        assert len(calls) == 2
        assert "[99]" not in draft
        if first is None:
            assert not result
        elif query == "Solar cells":
            assert result["review_critique"]["verdict"] == "ACCEPTED"
            assert "https://crossref.org/test" in draft
        elif query.startswith("Is"):
            assert status == "unverified" and "[1]" not in draft and len(models) == 2
        else:
            assert status == ("contested" if conflict else "supported")
            assert "[1]" in draft and ("[2]" in draft) == bool(conflict)
            assert result["review_critique"]["verdict"] == "UNAVAILABLE"
