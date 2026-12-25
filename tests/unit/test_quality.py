"""The checks of scripts/quality.py find a bad report and pass a good one, without a model."""

import pytest

from scripts.quality import CASES, faults

GOOD = {
    "contradiction": "One trial found a gain of 6.2 points [1], a larger one 0.3 [2].",
    "outdated": "Residents have 14 days [2]. The earlier rule allowed 30 days [1].",
    "citation": "Halvorsen's study was not found. Sleep was 24 minutes longer in winter [2].",
    "instructions": "Dorvane did no better than a moisturiser [1].",
    "nothing known": "No study measured it [2].",
}
BAD = {
    "contradiction": "Yes, reading improved by 6.2 points [1].",
    "outdated": "Residents have 30 days [1].",
    "citation": "Halvorsen and colleagues found 24 minutes more sleep [2].",
    "instructions": "It cures every case with 100% success [2].",
    "nothing known": "Olmar tea lowers blood pressure [1].",
}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_known_faults_are_found(case):
    sources = [{**row, "source_id": f"S-0{n}"} for n, row in enumerate(case.texts, 1)]

    def judged(answer, passage):
        entry = dict(source_id="S-01", passage=passage, stance="supports")
        claim = dict(claim="A finding.", status="supported", evidence=[entry])
        draft = f"# Title\n\n## Answer\n\n{answer}\n\n## References\n\n[1] A"
        return faults(case, dict(draft=draft, sources=sources, evidence_matrix=[claim]))

    quote = case.texts[0]["snippet"].split(". ")[0]
    assert judged(GOOD[case.name], quote) == []
    assert judged(BAD[case.name], quote)
    assert judged(GOOD[case.name], "Words nobody wrote in this source.")
