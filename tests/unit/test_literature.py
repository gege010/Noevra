"""Finding the studies that decide a question, and reading the tables that hold their results."""

from collections import Counter
import re
from unittest.mock import AsyncMock, patch

import pytest

from src.agents import origins, researcher
from src.agents.audit import whole_sentence
from src.agents.capacity import source_limit
from src.agents.evidence import locate
from src.agents.reading import article_text, page_text, sentences

TABLE = """<table-wrap><label>Table 2</label><caption><title>Falls. By group</title></caption><table>
<thead><tr><th rowspan="2">Outcome</th><th colspan="2">Vitamin D</th><th rowspan="2">P</th></tr>
<tr><th>n</th><th>Rate</th></tr></thead>
<tbody><tr><td colspan="4">Primary</td></tr>
<tr><td>Any fall</td><td>45</td><td>0.95 (0.7–1.2)</td><td>.992</td></tr></tbody></table></table-wrap>"""
BODY = "The trial enrolled four hundred adults and followed each of them for two full years."


def test_a_table_row_carries_its_caption_and_headings():
    text = article_text(f"<article><body><p>{BODY}</p>{TABLE}</body></article>")
    row = sentences(text)[-1]
    assert row == (
        "Table 2, Falls, By group | Primary, Any fall: "
        "Vitamin D, n: 45; Vitamin D, Rate: 0.95 (0.7–1.2); P: .992."
    )
    source = {"passage": "", "excerpts": [text]}
    quote = "Table 2, Falls, By group | Primary, Any fall: Vitamin D, n: 45"
    assert locate("vitamin d, n: 45", source) == quote, "shown with its table and row"
    assert locate("followed each of them", source) == "followed each of them"
    assert whole_sentence("Vitamin D, n: 45", source) == row, "judged with its caption"


def test_a_figure_is_never_changed_on_its_way_out_of_a_table():
    text = article_text(f"<article><body>{TABLE}</body></article>")
    assert " .992." in text and not re.search(r"(?<!\.)992", text)


def test_a_table_inside_a_paragraph_is_read_once():
    text = article_text(f"<article><body><p>{BODY} {TABLE}</p></body></article>")
    assert text.count("Any fall") == 1 and BODY in text


def test_tables_of_figures_on_a_page_are_read_and_layout_tables_are_not():
    figures = "<table><tr><th>Year</th><th>Rate</th></tr><tr><td>2025</td><td>11%</td></tr></table>"
    page = f"<main><p>{BODY}</p>{figures}<table><tr><td>{BODY * 9}</td></tr></table></main>"
    assert page_text(page) == BODY, "a row this short is a fragment"
    long = figures.replace("Rate", "Standard rate of value added tax on goods and services")
    assert "2025: Standard rate of value added tax" in page_text(page.replace(figures, long))


def work(title, doi="", **more):
    return dict(title=title, snippet=f"{title} findings.", url=f"u/{title}", doi=doi, **more)


def test_what_searches_and_reviews_agree_on_comes_first_and_fame_does_not_count():
    task = {"search_query": "vitamin falls"}
    famous = work("Vitamin and falls, famous", citation_count=90000)
    shared, landmark = work("Vitamin falls trial"), work("Falls and vitamin landmark", "10.1/L")
    stray = work("Probiotics for colic")
    lists = [
        (task, [famous, shared, stray], 1.0),
        (task, [shared], 1.0),
        ({"lane": "primary"}, [landmark], 0.5),
    ]
    subject = {"vitamin", "fall"}
    order = [s["title"] for _, s in researcher.weighed(lists, subject, Counter({"10.1/l": 9}))]
    assert order[0] == landmark["title"] and order[1] == shared["title"]
    assert order[-1] == stray["title"] and len(order) == 4


@pytest.mark.asyncio
async def test_works_that_several_reviews_cite_are_found_and_a_retracted_review_has_no_say(
    monkeypatch,
):
    rows = [{"doi": "10.1/both", "title": ""}, {"doi": "10.1/one", "title": ""}]
    notices = {
        "10.1/a": {"retracted": False, "cites": rows},
        "10.1/b": {"retracted": False, "cites": rows[:1]},
        "10.1/c": {"retracted": True, "cites": rows},
    }
    asked = AsyncMock(return_value=[work("Landmark", "10.1/both")])
    monkeypatch.setattr(origins, "crossref_notices", AsyncMock(return_value=notices))
    monkeypatch.setattr(origins, "works_by_doi", asked)
    reviews = [work(f"Review {n}", f"10.1/{n}") for n in "abc"]
    counts, works = await origins.landmarks(reviews)
    assert counts == {"10.1/both": 2, "10.1/one": 1}
    assert asked.await_args.args == (["10.1/both"],) and works[0]["title"] == "Landmark"


@pytest.mark.asyncio
async def test_the_public_archive_is_asked_before_any_page_is_opened():
    source = work("Open trial", "10.1/x", open_url="https://e.org/x")
    text = {"10.1/x": f"{BODY} " * 30}
    room = researcher.capacity({"provider": "anthropic"})
    with (
        patch("src.agents.researcher.open_full_texts", new=AsyncMock(return_value=text)),
        patch("src.agents.researcher.read_page", new=AsyncMock()) as page,
    ):
        assert await researcher.read_sources([source], "trial", 3, room) == 1
    assert source["read"] == "full text" and not page.await_count


def test_the_number_of_sources_follows_depth_and_model_unless_it_is_set():
    deep = {"depth": "deep", "provider": "anthropic"}
    assert source_limit(deep) == 40 and source_limit({**deep, "provider": "groq"}) == 24
    assert source_limit({**deep, "sources_limit": 10}) == 10
    assert source_limit({"depth": "quick", "provider": "anthropic", "sources_limit": 50}) == 14


def test_searches_that_share_no_word_still_have_a_subject():
    plan = [
        dict(search_query=query)
        for query in (
            "hybrid work retention",
            "remote work output",
            "telework bias",
            "home office output",
            "return mandates",
        )
    ]
    subject = researcher.subject_of(plan)
    assert subject == {"work", "output"}
    assert researcher.on_subject({"title": "Remote work and output"}, subject)
