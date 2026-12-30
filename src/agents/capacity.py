"""How much a model connection can take in, so that no model is held to another's limits.

Every model chooses its papers, reads their methods and results, and revises its own draft.
Connections that meter tokens per minute or run on the owner's machine do so in small steps:
two or three papers at a time and short instructions. The others read papers nearly whole,
weigh them as a specialist would and write at length. The rules of evidence are the same.
"""

from __future__ import annotations

from dataclasses import dataclass
import time

# Connections with small per-minute allowances or small context windows.
COMPACT = {"groq", "ollama", "custom"}


@dataclass(frozen=True)
class Capacity:
    wide: bool
    # Planning and search
    sources: dict[str, int]  # read in one run, unless the person sets another number
    searches: dict[str, int]
    per_search: dict[str, int]
    pages: dict[str, int]
    offered: int  # papers a choice is made from, and how much of each abstract is shown
    offered_text: int
    # Characters of full text kept from one paper, and shown at each shrink level
    kept_text: int
    abstract: tuple[int, int, int]
    full_text: tuple[int, int, int]
    # Checking
    batch_sources: int
    batch_text: int
    claims: int
    details: int  # sentences kept on how each study was done
    # Writing and comparing
    quotes: tuple[int, int, int]
    lengths: dict[str, str]
    compared_at_once: int
    compared_text: tuple[int, int, int]
    draft_text: tuple[int, int, int]
    redrafts: dict[str, int]


SMALL = Capacity(
    wide=False,
    sources={"quick": 8, "standard": 20, "deep": 24},
    searches={"quick": 4, "standard": 6, "deep": 8},
    per_search={"quick": 6, "standard": 8, "deep": 10},
    pages={"quick": 4, "standard": 6, "deep": 10},
    offered=24,
    offered_text=220,
    kept_text=6000,
    abstract=(1500, 800, 400),
    full_text=(3500, 1600, 600),
    batch_sources=4,
    batch_text=10000,
    claims=6,
    details=2,
    quotes=(420, 260, 150),
    lengths={"quick": "350 to 550", "standard": "800 to 1,300", "deep": "1,500 to 2,400"},
    compared_at_once=8,
    compared_text=(2600, 1400, 700),
    draft_text=(14000, 9000, 6000),
    redrafts={"quick": 1, "standard": 1, "deep": 2},
)
WIDE = Capacity(
    wide=True,
    sources={"quick": 14, "standard": 24, "deep": 40},
    searches={"quick": 5, "standard": 8, "deep": 12},
    per_search={"quick": 10, "standard": 12, "deep": 15},
    pages={"quick": 8, "standard": 16, "deep": 28},
    offered=90,
    offered_text=600,
    kept_text=30000,
    abstract=(6000, 3000, 1500),
    full_text=(30000, 9000, 3000),
    batch_sources=6,
    batch_text=90000,
    claims=14,
    details=6,
    quotes=(900, 500, 250),
    lengths={"quick": "600 to 900", "standard": "1,200 to 1,900", "deep": "2,200 to 3,500"},
    compared_at_once=14,
    compared_text=(9000, 4000, 1500),
    draft_text=(60000, 30000, 14000),
    redrafts={"quick": 1, "standard": 1, "deep": 2},
)


# A question one or two documents settle needs few searches and a short answer.
FACT_SEARCHES = 3
FACT_SOURCES = 6
FACT_LENGTH = "120 to 250"


def simple(state: dict) -> bool:
    """Whether the planner found the question to be one of fact. Deep research is never cut short."""
    return (state.get("contract") or {}).get("kind") == "fact" and state.get("depth") != "deep"


def source_limit(state: dict) -> int:
    """Sources a run may hold. Own documents and traced originals come on top."""
    own = capacity(state).sources
    depth = state.get("depth", "standard")
    limit = state.get("sources_limit") or own.get(depth, own["standard"])
    if depth == "quick":
        limit = min(limit, own["quick"])
    if simple(state):
        limit = min(limit, FACT_SOURCES)
    traced = sum(bool(source.get("traced")) for source in state.get("sources") or [])
    return limit + len(state.get("documents") or []) + traced


def capacity(state: dict) -> Capacity:
    compact = state.get("provider", "groq") in COMPACT or str(state.get("model")).endswith(":free")
    return SMALL if compact else WIDE


def effort(state: dict, demanding: bool = False) -> str:
    """How long a reasoning model should think. Writing and deep research earn more."""
    return "high" if demanding or state.get("depth") == "deep" else "medium"


def time_limit(depth: str, base: int) -> int:
    """Seconds one investigation may take. Deep research reads several rounds of papers."""
    return base * 2 if depth == "deep" else base


def time_for_more(state: dict, share: float) -> bool:
    """Whether less than this share of the time has gone, so a long run ends with a report."""
    limit = state.get("time_limit")
    return not limit or time.monotonic() - state["started_at"] < share * limit
