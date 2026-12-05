from collections.abc import Callable

from langgraph.graph import END, START, StateGraph

from app.agent.state import WorkflowState

STAGES = (
    "ingest",
    "parse",
    "classify",
    "extract",
    "validate_evidence",
    "reconcile",
    "retrieve",
    "validate_requirements",
    "summarize",
    "await_review",
)


def build_graph(nodes: dict[str, Callable[[WorkflowState], dict]]):
    if set(nodes) != set(STAGES):
        raise ValueError("The workflow must contain exactly the permitted administrative stages.")
    graph = StateGraph(WorkflowState)
    previous = START
    for name in STAGES:
        graph.add_node(name, nodes[name])
        graph.add_edge(previous, name)
        previous = name
    graph.add_edge(previous, END)
    return graph.compile()
