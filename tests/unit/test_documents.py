"""The person's own files become sources, and never leave more behind than they should."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF

from src.agents.reading import paper_body, pdf_document, pdf_text, untitled
from src.main import app
from src.services import document_service
from tests.unit.test_research_loop import PLAN, paper, run_graph

SENTENCE = "Sleep improved by 21 minutes in the group that walked in the park every day. "


def pdf(text, title=""):
    file = FPDF()
    if title:
        file.set_title(title)
    file.add_page()
    file.set_font("Helvetica", size=11)
    file.multi_cell(0, 6, text)
    return bytes(file.output())


@pytest.fixture
def client():
    with patch("src.services.document_service.crossref_record", new=AsyncMock(return_value={})):
        with TestClient(app) as running:
            yield running


def test_text_of_a_pdf_reads_as_running_prose():
    found = pdf_document(pdf(SENTENCE * 8, "Walking and sleep in older adults"))
    assert SENTENCE.strip() in found["text"] and found["pages"] == 1
    assert found["title"] == "Walking and sleep in older adults"
    assert pdf_document(b"%PDF-1.7 broken") is None
    file = FPDF()
    file.add_page()
    for size, line in ((9, "Volume 12"), (22, "Green streets and"), (22, "heart health")):
        file.set_font("Helvetica", size=size)
        file.cell(0, 12, line, new_x="LMARGIN", new_y="NEXT")
    file.set_font("Helvetica", size=11)
    file.multi_cell(0, 6, SENTENCE * 4)
    assert pdf_document(bytes(file.output()))["headline"] == "Green streets and heart health"
    assert untitled("https://a.org/x.pdf") and untitled("Microsoft Word - final.docx")
    assert untitled("9 APRIL 2026") and not untitled("Calcium and fracture risk")
    pages = [
        f"Journal of Sleep\nOpening {n}.\nThe improve-\nment was {n}0 large.\n{n}"
        for n in range(1, 5)
    ]
    assert pdf_text(pages).startswith("Opening 1. The improvement was 10 large. Opening 2.")
    body = "A finding. " * 20
    assert paper_body(f"{body}References [1] Someone else found more.") == body.strip()
    assert paper_body("References are discussed first. " + body).startswith("References are")


def test_a_document_is_added_once_and_refused_with_a_reason(client):
    def add(name, body):
        return client.post("/api/v1/documents", content=body, headers={"X-File-Name": name})

    first = add("walking%20study.pdf", pdf(SENTENCE * 8)).json()
    assert first["title"] == "walking study" and first["pages"] == 1 and "text" not in first
    assert client.get(f"/api/v1/documents/{first['id']}").json() == first
    assert "scan" in add("scan.pdf", pdf(" ")).json()["detail"]
    assert "Add a PDF" in add("run.exe", b"MZ").json()["detail"]
    assert client.get("/api/v1/documents/..%2F..%2Fsecret").status_code == 404
    assert client.delete(f"/api/v1/documents/{first['id']}").status_code == 200
    assert document_service.missing([first["id"]]) == [first["id"]]


def test_an_investigation_needs_its_documents_to_exist(client):
    body = dict(query="Do parks help?", provider="groq", model="m", api_key="k")
    gone = client.post("/api/v1/research", json={**body, "documents": ["0" * 20]})
    assert gone.status_code == 422 and "no longer on this computer" in gone.json()["detail"]
    assert client.post("/api/v1/research", json={**body, "documents": ["../x"]}).status_code == 422
    nothing = dict(include_academic=False, include_web=False)
    assert client.post("/api/v1/research", json={**body, **nothing}).status_code == 422


@pytest.mark.asyncio
async def test_a_document_is_named_by_its_own_doi_only():
    own = {"title": "Walking and sleep", "doi": "10.1000/own", "published_date": "2024"}
    cited = {"title": "Quantum gravity revisited", "doi": "10.1000/cited"}
    text = f"Walking and sleep. doi:10.1000/own. {SENTENCE * 5}".encode()
    with patch(
        "src.services.document_service.crossref_record", new=AsyncMock(side_effect=[own, cited])
    ):
        assert (await document_service.add("a.txt", text))["title"] == "Walking and sleep"
        assert (await document_service.add("b.txt", text + b"."))["title"] == "b"


@pytest.mark.asyncio
async def test_own_documents_are_sources_even_without_any_search():
    with patch("src.services.document_service.crossref_record", new=AsyncMock(return_value={})):
        added = await document_service.add("my notes.txt", (SENTENCE * 6).encode())

    async def search(query, max_results):
        return [paper("other", "Sleep was unchanged near parks.")]

    claim = dict(
        claim="Walking in parks adds 21 minutes of sleep.",
        question=1,
        status="supported",
        evidence=[dict(source_id="S-01", passage=SENTENCE.strip(), stance="supports")],
    )
    script = dict(
        planner=[PLAN],
        verifier=[dict(evidence_ledger=[claim])],
        writer=["# T\n\n## Answer\nSleep improved by 21 minutes [1]. " + "Detail. " * 130],
        reviewer=[dict(overall_score=8, verdict="ACCEPTED")],
    )
    result, calls, _ = await run_graph(
        script, search, documents=[added["id"]], include_academic=False, include_web=False
    )
    assert [s["title"] for s in result["sources"]] == ["my notes"]
    assert result["evidence_matrix"][0]["evidence"][0]["passage"] == SENTENCE.strip()
    assert calls["verifier"] == 1, "there is nowhere to search again"
    result, _, _ = await run_graph(script, search, documents=[added["id"]], depth="quick")
    assert [s["title"] for s in result["sources"]] == ["my notes", "other"]
