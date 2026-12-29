from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

import pytest
from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)


def test_health_endpoint():
    with (
        patch("src.api.v1.health._check_groq", new=AsyncMock(return_value=True)),
        patch("src.api.v1.health._check_tavily", new=AsyncMock(return_value=True)),
        patch("src.api.v1.health._check_arxiv", new=AsyncMock(return_value=True)),
    ):
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert data["status"] in ["healthy", "degraded", "unhealthy"]


def test_research_endpoint_accepts_valid_query():
    # Use patch to prevent actual background task execution in DB
    with (
        patch("src.services.research_service.ResearchService.create_job") as mock_create,
        patch("src.services.job_runtime.runtime.start"),
    ):
        mock_create.return_value = None
        response = client.post(
            "/api/v1/research",
            json={
                "query": "Valid research query for testing",
                "max_iterations": 2,
                "api_key": "test-key",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert "job_id" in data
        assert data["status"] == "queued"


def test_plan_endpoint_returns_an_editable_plan_or_a_safe_reason():
    from src.agents.calls import ResearchError

    body = {"query": "Do parks improve sleep?", "api_key": "test-key", "guidance": "Trials only"}
    plan = {"contract": {"must_resolve": ["a"]}, "plan": [{"lane": "primary"}]}
    with patch("src.api.v1.research.planner_node", new=AsyncMock(return_value=plan)) as node:
        response = client.post("/api/v1/research/plan", json=body)
    assert response.json() == {"contract": plan["contract"], "vectors": plan["plan"]}
    assert node.await_args.args[0]["guidance"] == "Trials only"
    failing = AsyncMock(side_effect=ResearchError("Usage limit reached."))
    with patch("src.api.v1.research.planner_node", new=failing):
        response = client.post("/api/v1/research/plan", json=body)
    assert response.status_code == 502 and response.json()["detail"] == "Usage limit reached."
    assert client.post("/api/v1/research/plan", json={"query": "No connection"}).status_code == 422


def test_library_map_keeps_status_certainty_and_independent_sources():
    from src.api.v1.research import _small_map

    sources = [{"source_id": "S-1"}, {"source_id": "S-2"}, {"source_id": "S-3"}]
    evidence = [
        {"source_id": "S-1", "stance": "supports"},
        {"source_id": "S-1", "stance": "supports"},
        {"source_id": "S-3", "stance": "supports"},
        {"source_id": "S-2", "stance": "weakens"},
        {"source_id": "gone", "stance": "supports"},
    ]
    rated = {"status": "contested", "evidence": evidence, "certainty": {"level": "low"}}
    drawn = _small_map(sources, [rated, {**rated, "independent": 1}, {}])
    assert drawn["claims"] == [
        ["contested", "low", 2],
        ["contested", "low", 1],
        ["unverified", None, 0],
    ]
    assert _small_map(sources, []) is None


@pytest.mark.asyncio
async def test_stream_asks_a_new_reader_to_look_at_once():
    """The first step may finish before the page subscribes to later ones."""
    from src.api.v1.research import stream_job_telemetry

    job = SimpleNamespace(id="job", status="researching", error=None)
    with patch("src.api.v1.research.ResearchService") as service:
        service.return_value.get_job = AsyncMock(return_value=job)
        response = await stream_job_telemetry("job", db=None)
        first = await anext(response.body_iterator)
        await response.body_iterator.aclose()
    assert first["event"] == "status"
