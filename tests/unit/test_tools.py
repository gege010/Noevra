"""Unit tests for research tools."""

import httpx
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from src.agents import researcher, tools
from src.agents.capacity import WIDE
from src.agents.contracts import ResearchVector
from src.agents.reading import portions, terms
from src.agents.tools import tavily_search, arxiv_search


@pytest.mark.asyncio
async def test_tavily_search_no_api_key():
    with (
        patch("src.agents.tools.settings") as mock_settings,
        patch("src.agents.tools.open_web_search", new=AsyncMock(return_value=[])) as fallback,
    ):
        mock_settings.tavily_api_key = ""
        result = await tavily_search("test query")
        assert result == []
        fallback.assert_awaited_once_with("test query", max_results=10)


@pytest.mark.asyncio
async def test_tavily_search_success():
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "results": [
            {"title": "Test Paper", "url": "https://example.com", "content": "Test snippet"}
        ]
    }
    with patch("src.agents.tools.settings") as mock_settings:
        mock_settings.tavily_api_key = "test-key"
        with patch("httpx.AsyncClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.__aenter__.return_value.post.return_value = mock_response
            mock_client.return_value = mock_instance
            result = await tavily_search("test query")
            assert len(result) == 1
            assert result[0]["title"] == "Test Paper"
            assert result[0]["source_type"] == "web"


@pytest.mark.asyncio
async def test_tavily_search_rate_limit():
    mock_response = MagicMock()
    mock_response.status_code = 429
    with patch("src.agents.tools.settings") as mock_settings:
        mock_settings.tavily_api_key = "test-key"
        with patch("httpx.AsyncClient") as mock_client:
            mock_instance = AsyncMock()
            mock_instance.__aenter__.return_value.post.return_value = mock_response
            mock_client.return_value = mock_instance
            from src.exceptions.handlers import TavilyRateLimitError

            with pytest.raises(TavilyRateLimitError):
                await tavily_search("test")


@pytest.mark.asyncio
async def test_named_sites_are_searched_on_their_own_and_share_the_list(monkeypatch):
    asked = []

    async def post(_self, _url, json, timeout):
        only = json.get("include_domains")
        asked.append(only)
        site = "https://www.bps.go.id" if only else "https://blog.example"
        rows = [
            {"title": "t", "url": f"{site}/{n}", "content": "c", "published_date": date}
            for n, date in enumerate(["Tue, 01 Dec 2026 00:00:00 GMT", None])
        ]
        shared = {"title": "t", "url": "https://both.example/", "content": "c"}
        return httpx.Response(200, json={"results": [*rows, shared]})

    monkeypatch.setattr("src.agents.tools.settings.tavily_api_key", "test-key")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    rows = await tavily_search("inflation", 10, ("bps.go.id",))
    assert sorted(asked, key=bool) == [None, ["bps.go.id"]]
    assert [row["journal"] for row in rows] == [
        "bps.go.id",
        "blog.example",
        "bps.go.id",
        "blog.example",
        "both.example",
    ]
    assert [row["published_date"] for row in rows[:3]] == ["2026-12-01", "2026-12-01", ""]


def test_a_plan_keeps_only_plain_domains():
    search = ResearchVector(
        lane="primary",
        title="Rules",
        search_query="ai act dates",
        target_engine="web",
        sites=["https://www.EUR-Lex.europa.eu/eli", "the Commission", 7, "who.int"],
    )
    assert search.sites == ["eur-lex.europa.eu", "who.int"]


@pytest.mark.asyncio
async def test_arxiv_search_parses_atom():
    atom_xml = """<?xml version="1.0"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Test Paper Title</title>
        <summary>This is the abstract.</summary>
        <author><name>John Doe</name></author>
        <author><name>Jane Smith</name></author>
        <id>http://arxiv.org/abs/2401.00001v1</id>
        <published>2024-01-01T00:00:00Z</published>
      </entry>
    </feed>"""
    with patch("httpx.AsyncClient") as mock_client:
        mock_instance = AsyncMock()
        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.text = atom_xml
        mock_instance.__aenter__.return_value.get.return_value = mock_response
        mock_client.return_value = mock_instance
        results = await arxiv_search("RAG & adaptation+alignment")
        assert (
            mock_instance.__aenter__.return_value.get.call_args.kwargs["params"]["search_query"]
            == "all:RAG AND all:adaptation AND all:alignment"
        )
        assert len(results) == 1
        assert results[0]["title"] == "Test Paper Title"
        assert results[0]["authors"] == ["John Doe", "Jane Smith"]
        assert results[0]["source_type"] == "arxiv"


@pytest.fixture
def quiet_indexes(monkeypatch):
    monkeypatch.setattr(tools, "_resting", {})
    monkeypatch.setattr(tools, "_next_turn", {})
    monkeypatch.setattr(tools.asyncio, "sleep", AsyncMock())


@pytest.mark.asyncio
async def test_a_refusal_is_reported_and_the_index_is_left_alone(quiet_indexes):
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(429, headers={"Retry-After": "35"})

    real = httpx.AsyncClient
    with patch(
        "src.agents.tools.httpx.AsyncClient",
        side_effect=lambda **_: real(transport=httpx.MockTransport(handler)),
    ):
        for _ in range(2):
            with pytest.raises(tools.SearchUnavailable):
                await tools.openalex_search("four day week")
    assert calls == ["api.openalex.org"]


@pytest.mark.asyncio
async def test_a_brief_refusal_is_retried(quiet_indexes):
    answers = [httpx.Response(429), httpx.Response(200, json={"message": {"items": []}})]
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: answers.pop(0)))
    with patch("src.agents.tools.httpx.AsyncClient", return_value=client):
        assert await tools.crossref_search("four day week") == []
    assert not answers


@pytest.mark.asyncio
async def test_open_copies_are_matched_by_their_own_doi_and_read_without_references(quiet_indexes):
    body = "Weight fell by 3.1 kg in the fasting group <xref ref-type='bibr'>4</xref> over twelve months of follow up."
    article = """<article><front><article-id pub-id-type="doi">{doi}</article-id></front>
    <body><sec><p>{body}</p></sec></body><back><ref-list><p>{ref}</p></ref-list></back></article>"""
    xml = "".join(
        article.format(doi=doi, body=body, ref="A cited paper with 10.1/own in it. " * 3)
        for doi in ("10.1/OWN", "10.1/other")
    )

    def handler(request):
        if "esearch" in request.url.path:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["1", "2"]}})
        return httpx.Response(200, text=xml)

    real = httpx.AsyncClient
    with patch(
        "src.agents.tools.httpx.AsyncClient",
        side_effect=lambda **_: real(transport=httpx.MockTransport(handler)),
    ):
        texts = await tools.open_full_texts(["10.1/own"])
    assert texts == {
        "10.1/own": "Weight fell by 3.1 kg in the fasting group over twelve months of follow up."
    }


@pytest.mark.asyncio
async def test_pages_that_refuse_to_open_are_extracted_and_make_room_for_others(monkeypatch):
    sources = [
        dict(source_id=f"S-0{n}", title="Rule", source_type="web", url=f"https://x.test/{n}")
        for n in (1, 2, 3)
    ]
    body = "The rule applies from 2 December 2027 to every high-risk system. " * 40
    extract = AsyncMock(return_value={"https://x.test/2": body})
    monkeypatch.setattr(
        researcher,
        "read_page",
        AsyncMock(side_effect=lambda url, **_: body if url[-1] == "3" else ""),
    )
    monkeypatch.setattr(researcher, "extract_pages", extract)
    sources[1]["read"] = "full text"  # as a saved report has it, without the text itself
    assert await researcher.read_sources(sources, "When does the rule apply?", 2, WIDE) == 2
    assert [source.get("read") for source in sources] == [None, "full text", "full text"]
    assert extract.await_args_list[0].args[0] == ["https://x.test/1", "https://x.test/2"]


def test_the_part_of_a_long_text_that_answers_is_kept():
    filler = "The rule on systems sets out duties for providers of systems and their conformity. "
    text = filler * 400 + "The date of application is deferred to December 2027. " + filler * 400
    kept = " ".join(portions(text, terms("When is the application of the rule deferred?"), 6000))
    assert "deferred to December 2027" in kept and len(kept) <= 6000
