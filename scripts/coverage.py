"""Whether a search puts the studies that decide a question before the model.

Six questions with well-known landmark studies, and searches that models planned for them.
Every index is asked for real, but no model is: this measures search and order, not judgement,
and spends no provider quota. OpenAlex allows about a hundred searches a day without a key.

    python scripts/coverage.py                       every topic, about fifty OpenAlex searches
    python scripts/coverage.py --only alcohol-heart
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import structlog  # noqa: E402

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))

from src.agents import researcher, tools  # noqa: E402
from src.agents.calls import ResearchError  # noqa: E402
from src.agents.state import default_state  # noqa: E402

TOPICS = json.loads((ROOT / "tests/data/landmarks.json").read_text(encoding="utf-8"))


async def offered(topic: dict) -> list[dict]:
    """What the model would be shown to choose from, in order."""
    seen: list[dict] = []

    async def record(_state, found, *_args, **_options):
        seen.extend(source for _, source in found)
        return []

    plan = {"vectors": topic["searches"], "contract": {"kind": "evidence"}}
    state = default_state(topic["question"], "coverage", provider="anthropic", plan=plan)
    researcher.choose = record
    try:
        await researcher.researcher_node(state)
    except ResearchError:
        pass  # Nothing was chosen, so nothing was read. The list is what counts here.
    return seen


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--only", nargs="*", choices=list(TOPICS))
    options = parser.parse_args()
    shown = researcher.capacity({"provider": "anthropic"}).offered
    total = found = 0
    for name in options.only or TOPICS:
        began = time.monotonic()
        rows = await offered(TOPICS[name])
        places = {(row.get("doi") or "").casefold(): n for n, row in enumerate(rows, 1)}
        wanted = [doi.casefold() for doi in TOPICS[name]["landmarks"]]
        hits = [doi for doi in wanted if places.get(doi, shown + 1) <= shown]
        total, found = total + len(wanted), found + len(hits)
        took = time.monotonic() - began
        print(f"{name:18} {len(hits)}/{len(wanted)} of {len(rows)} candidates, {took:.0f} s")
        for doi in wanted:
            if doi not in hits:
                place = places.get(doi)
                print(f"    missed {doi}" + (f" (place {place})" if place else ""))
    if tools._resting:
        print(f"\nNot a fair measure: {', '.join(tools._resting)} stopped answering.")
    print(f"\n{found} of {total} landmark studies reach the model.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
