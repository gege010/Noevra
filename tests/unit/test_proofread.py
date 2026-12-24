"""Every sentence of a report must be something its cited sources state."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.agents.proofread import Headings, proofread, split_sentences, summary, units_of, unmatched

SOURCES = [
    dict(source_id="S-01", title="Trial", passage="Sleep improved by 12.4 minutes near parks."),
    dict(source_id="S-02", title="Letter", passage="The trial counted some people twice."),
]
NAMES = Headings("Answer", "Where sources disagree", "What remains open")
LEDGER = [
    dict(
        claim="Parks improve sleep.",
        status="supported",
        question=1,
        evidence=[
            dict(source_id="S-01", passage="Sleep improved by 12.4 minutes", stance="supports")
        ],
    )
]
DRAFT = """# Parks improve sleep for everyone

## Answer
Sleep improved by about 12 minutes near parks. It improved in every single age group. [1]

## What does the letter say?
Several large trials found nothing at all [2]. Additionally, the trial counted some people twice [1].

## What remains open
- Nobody has ever studied parks at night."""


def readings(*rows):
    return json.dumps({"readings": [dict(n=n, **row) for n, row in enumerate(rows, 1)]})


async def run(draft, *replies, **state):
    answers = [SimpleNamespace(content=text, response_metadata={}) for text in replies]
    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=answers))
    state = {"query": "Do parks help sleep?", "contract": {"must_resolve": ["Letter?"]}, **state}
    with patch("src.agents.proofread.create_llm", return_value=model):
        result = await proofread(state, draft, SOURCES, LEDGER, NAMES)
    return *result, model


def test_sentences_keep_their_markers_and_join_back_together():
    text = "Doe et al. found 1.3 kg [1]. More came later. [2] Then U. Smith agreed."
    assert split_sentences(text) == [
        "Doe et al. found 1.3 kg [1]. ",
        "More came later. [2] ",
        "Then U. Smith agreed.",
    ]
    units = units_of(DRAFT.split("\n"), NAMES)
    assert [unit.kind for unit in units] == ["heading"] + ["sentence"] * 4
    assert units[1].sources == {1} and units[0].sources == {1, 2}


def test_rounded_figures_match_and_invented_ones_do_not():
    assert unmatched("About 12 of 30, or 1.3 [4].", {"12.4", "1.29"}) == ["30"]


@pytest.mark.asyncio
async def test_unsupported_text_is_corrected_removed_or_given_its_right_source():
    text, record, model = await run(
        DRAFT,
        readings(
            dict(verdict="partly", added="for everyone", correction="Parks improve sleep"),
            dict(verdict="stated", found_in=[1]),
            dict(verdict="partly", added="words that are not there", found_in=[1]),
            dict(verdict="absent"),
            dict(verdict="stated", found_in=[2]),
        ),
        readings(dict(verdict="stated", found_in=[1])),
    )
    assert text.startswith("# Parks improve sleep\n")
    assert "every single age group" in text, "an objection must point at words that are there"
    assert "Several large trials" not in text
    assert "The trial counted some people twice [2]." in text and "Additionally" not in text
    assert "at night" in text, "open questions assert nothing"
    assert record["complete"] and len(record["changes"]) == 2 and record["recited"] == 1
    assert "1 corrected, 1 removed, 1 given the right citation" in summary(record)


@pytest.mark.asyncio
async def test_a_correction_with_a_new_figure_or_a_failed_reading_is_not_used():
    draft = "# T\n\n## Answer\nParks improve sleep and mood [1]."
    partly = dict(verdict="partly", added="and mood")
    text, *_ = await run(draft, readings({**partly, "correction": "Sleep rose by 40 minutes."}))
    assert "40" not in text and "Parks improve sleep [1]." in text, "the checked claim takes over"
    _, record, _ = await run(
        draft,
        readings({**partly, "correction": "Parks improve mood."}),
        readings(dict(verdict="absent")),
    )
    assert record["changes"][0]["now"] == ""


@pytest.mark.asyncio
async def test_an_unfinished_comparison_keeps_the_draft_and_says_so():
    text, record, model = await run(DRAFT, readings(dict(verdict="stated")), "{}", "{}")
    assert text == DRAFT and not record["complete"]
    assert "did not finish" in summary(record)


@pytest.mark.asyncio
async def test_talk_about_the_workings_goes_and_takes_its_empty_section_along():
    draft = """# T

## Answer
Parks improve sleep near homes [1].

## What does the letter say?
The trial counted people twice [2].

## Where sources disagree
No source in the ledger disagrees with this."""
    good = dict(verdict="stated", found_in=[1, 2])
    text, *_ = await run(draft, readings(good, good, dict(verdict="open")))
    assert "ledger" not in text and "disagree" not in text and "counted people twice" in text


@pytest.mark.asyncio
async def test_emptied_sections_in_indonesian_leave_no_bare_heading_or_loose_therefore():
    draft = """# T

## Jawaban
Tidur membaik di dekat taman [1].

## Apa isi surat itu?
Tidak ada studi lain yang pernah dilakukan. Oleh karena itu, uji coba menghitung orang dua kali [2].

## Apakah ada bahaya?
Tidak ada bukti bahaya apa pun di dunia [2].

## Di mana sumber berbeda
Tidak ada klaim yang bersengketa di sini."""
    names = Headings("Jawaban", "Di mana sumber berbeda", "Yang belum terjawab")
    good, gone = dict(verdict="stated", found_in=[1, 2]), dict(verdict="absent")
    answer = readings(good, gone, good, gone, gone)
    model = SimpleNamespace(
        ainvoke=AsyncMock(return_value=SimpleNamespace(content=answer, response_metadata={}))
    )
    state = dict(query="q", language="id", contract=dict(must_resolve=["Surat?", "Bahaya?"]))
    with patch("src.agents.proofread.create_llm", return_value=model):
        text, record = await proofread(state, draft, SOURCES, LEDGER, names)
    assert record["checked"] == 5, "fixed headings and questions are not claims"
    assert "Apa isi surat itu?\nUji coba menghitung orang dua kali [2]." in text
    assert text.endswith("## Apakah ada bahaya?\nBukti yang ditemukan belum menjawab bagian ini.")
