"""The research loop: plan, search, check, and return for what is still missing."""

from __future__ import annotations

from functools import lru_cache

from langgraph.graph import END, StateGraph

from src.agents.planner import planner_node
from src.agents.researcher import researcher_node
from src.agents.reviewer import reviewer_node
from src.agents.state import AgentState
from src.agents.verifier import verifier_node
from src.agents.writer import writer_node


def after_checking(state: AgentState) -> str:
    """Search again while sub-questions are open and the budget allows it."""
    return "researcher" if state.get("status") == "researching" else "writer"


def after_review(state: AgentState) -> str:
    """A wording problem goes back to the writer; missing evidence goes back to search."""
    return {"researching": "researcher", "writing": "writer"}.get(state.get("status", ""), END)


NEXT = {
    "researching": "researcher",
    "verifying": "verifier",
    "writing": "writer",
    "reviewing": "reviewer",
}


def first_step(state: AgentState) -> str:
    """A new run is planned first. A resumed one goes on after its last finished step."""
    return NEXT.get(state.get("status", ""), "planner")


def build_supervisor_graph():
    graph = StateGraph(AgentState)
    graph.add_node("planner", planner_node)
    graph.add_node("researcher", researcher_node)
    graph.add_node("verifier", verifier_node)
    graph.add_node("writer", writer_node)
    graph.add_node("reviewer", reviewer_node)
    graph.set_conditional_entry_point(first_step, ["planner", *NEXT.values()])
    graph.add_edge("planner", "researcher")
    graph.add_edge("researcher", "verifier")
    graph.add_conditional_edges("verifier", after_checking, ["researcher", "writer"])
    graph.add_edge("writer", "reviewer")
    graph.add_conditional_edges("reviewer", after_review, ["researcher", "writer", END])
    return graph.compile()


@lru_cache
def get_supervisor_graph():
    return build_supervisor_graph()
