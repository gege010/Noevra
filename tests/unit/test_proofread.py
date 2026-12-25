"""Every sentence of a report must be something its cited sources state."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.agents.proofread import (
    Headings,
    Unit,
    credited_rightly,
    proofread,
    rebuild,
    source_text,
    split_sentences,
    summary,
    units_of,
    unmatched,
    usable_correction,
)
from src.agents.reading import terms
from src.agents.references import cited_numbers, name_studies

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


def test_a_correction_takes_figures_only_from_checked_passages():
    # The same trial also gives 1.69, for another comparison.
    source = dict(
        SOURCES[0], passage="Sleep improved by 12.4 minutes near parks, or 1.69 by roads."
    )
    unit = Unit("Parks improve sleep by 12 minutes for all [1].", "sentence", 0, {1})
    used = [
        usable_correction(unit, text, [source], LEDGER)
        for text in ("Parks improve sleep by 12.4 minutes.", "Parks improve sleep by 1.69 minutes.")
    ]
    assert used == ["Parks improve sleep by 12.4 minutes [1].", ""]


@pytest.mark.asyncio
async def test_a_brief_remark_goes_when_the_sentence_it_points_at_was_cut_down():
    draft = "# T\n\n## Answer\nSleep improved, perhaps from quiet [1]. That explanation is untested [1]."
    text, *_ = await run(
        draft,
        readings(
            dict(verdict="partly", added="perhaps from quiet", correction="Sleep improved."),
            dict(verdict="open"),
        ),
        readings(dict(verdict="stated")),
    )
    assert "Sleep improved [1]." in text and "explanation" not in text


@pytest.mark.asyncio
async def test_two_sentences_cut_down_to_the_same_fact_say_it_once():
    draft = (
        "# T\n\n## Answer\nParks improve sleep for all [1]. So parks improve sleep in cities [1]."
    )
    cut = dict(verdict="partly", correction="Parks improve sleep.")
    text, *_ = await run(
        draft,
        readings({**cut, "added": "for all"}, {**cut, "added": "in cities"}),
        readings(dict(verdict="stated"), dict(verdict="stated")),
    )
    assert text.count("Parks improve sleep [1].") == 1 and "cities" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["stated", "absent"])
async def test_a_sentence_keeps_its_subject_when_its_opening_goes(verdict):
    draft = "## Diets\n\nTimed eating gives a weaker signal. Six trials found 12.4 minutes more sleep [1]."
    named = "Six trials of timed eating found 12.4 minutes more sleep."
    replies = [
        {"readings": [{"n": 1, "verdict": "absent"}, {"n": 2, "verdict": "stated"}]},
        {"rows": [{"n": 1, "after": named}]},
        {"readings": [{"n": 1, "verdict": verdict}]},
    ]
    model = SimpleNamespace(
        ainvoke=AsyncMock(side_effect=[SimpleNamespace(content=json.dumps(x)) for x in replies])
    )
    state = dict(query="Q?", provider="groq", model="m", api_key="k", auth_type="api_key")
    with patch("src.agents.proofread.create_llm", return_value=model):
        text, _ = await proofread(state, draft, SOURCES, LEDGER, NAMES)
    assert "weaker signal" not in text
    # The subject is named only when the sources state the sentence that way.
    assert ("of timed eating" in text) == (verdict == "stated")
    assert "12.4 minutes more sleep [1]." in text


def test_a_correction_may_not_strip_the_date_from_a_figure():
    unit = Unit("Prices rose 12.4 percent in July 2026 after the change [1].", "sentence", 0, {1})
    assert not usable_correction(unit, "Prices rose 12.4 percent.", SOURCES, [])
    assert usable_correction(unit, "Prices rose 12.4 percent in July 2026.", SOURCES, [])
    assert usable_correction(unit, "Prices rose after the change.", SOURCES, [])


def test_the_end_of_a_long_source_is_shown_when_it_is_what_matters():
    filler = "The rule sets out the duties of providers of systems in general terms. " * 200
    end = "Systems used by public authorities must comply by 2 August 2030."
    source = dict(source_id="S-01", title="Rule", passage="A rule.", excerpts=[filler, end])
    wanted = terms("When must public authorities comply?")
    for limit in (9000, 1400):
        shown = source_text(source, [], wanted, limit)
        assert sum(map(len, shown)) <= limit + 10
        assert limit < 2000 or end in " ".join(shown)


@pytest.mark.parametrize(
    "text,language,expected",
    [
        ("Doe et al. found it [2].", "en", "The study's authors found it [2]."),
        ("It rose, said Doe and colleagues [2].", "en", "It rose, said the study's authors [2]."),
        ("Doe dkk. menemukannya [2].", "id", "Para peneliti studi itu menemukannya [2]."),
        ("Doe et al. found it [1].", "en", "Doe et al. found it [1]."),
        ("Roe et al. said so [1][2].", "en", "Roe et al. said so [1][2]."),
    ],
)
def test_a_finding_is_not_credited_to_researchers_its_source_never_names(text, language, expected):
    sources = [dict(SOURCES[0], authors=["Jo Doe"]), dict(SOURCES[1], passage="As Roe wrote.")]
    unit = Unit(text, "sentence", 0, cited_numbers(text))
    assert credited_rightly(unit, sources, language) == expected


def test_a_table_keeps_its_header_until_its_last_row_goes():
    table = "| Study | Result |\n| --- | --- |\n| One trial of parks | 12 minutes [1] |\n| Another trial of parks | 40 minutes [1] |"
    lines = f"## Results\nSleep rose in both of them [1].\n\n{table}\n\nAfter the table [1].".split(
        "\n"
    )
    units = units_of(lines, NAMES)
    rows = [i for i, unit in enumerate(units) if unit.kind == "row"]
    one = rebuild(lines, units, {rows[1]: ""}, {})
    assert "| Study | Result |\n| --- | --- |\n| One trial of parks | 12 minutes [1] |\n" in one
    none = rebuild(lines, units, dict.fromkeys(rows, ""), {})
    assert "|" not in none and none.endswith("After the table [1].")


def test_a_number_used_as_a_word_becomes_a_name():
    sources = [
        dict(authors=["John Trepanowski", "A. Kroeger"]),
        dict(authors=["Ada Lin"]),
        dict(journal="bps.go.id"),
        {},
    ]
    text = (
        "Third, [1] is one trial [1]. [2] finds more, since [3] shows it. [4] adds. Sleep rose [2]."
    )
    assert name_studies(text, sources) == (
        "Third, the study by Trepanowski et al. [1] is one trial [1]. The study by Lin [2] finds "
        "more, since bps.go.id [3] shows it. [4] adds. Sleep rose [2]."
    )
    assert (
        name_studies("[1] menemukan", sources, "id") == "Studi oleh Trepanowski dkk. [1] menemukan"
    )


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
