"""LangGraph StateGraph construction for repository investigation."""

from langgraph.graph import END, START, StateGraph

from app.agents.nodes import InvestigationNodes
from app.agents.state import InvestigationGraphState


def build_investigation_graph(nodes: InvestigationNodes):
    """Build and compile the bounded single-orchestrated-workflow LangGraph graph."""
    builder = StateGraph(InvestigationGraphState)

    builder.add_node("validate_request", nodes.validate_request)
    builder.add_node("plan_investigation", nodes.plan_investigation)
    builder.add_node("retrieve_evidence", nodes.retrieve_evidence)
    builder.add_node("evaluate_evidence", nodes.evaluate_evidence)
    builder.add_node("prepare_iterative_retrieval", nodes.prepare_iterative_retrieval)
    builder.add_node("generate_report", nodes.generate_report)
    builder.add_node("validate_final_report", nodes.validate_final_report)

    builder.add_edge(START, "validate_request")
    builder.add_edge("validate_request", "plan_investigation")
    builder.add_edge("plan_investigation", "retrieve_evidence")
    builder.add_edge("retrieve_evidence", "evaluate_evidence")
    builder.add_conditional_edges(
        "evaluate_evidence",
        nodes.route_after_evaluation,
        {
            "iterate": "prepare_iterative_retrieval",
            "report": "generate_report",
        },
    )
    builder.add_edge("prepare_iterative_retrieval", "retrieve_evidence")
    builder.add_edge("generate_report", "validate_final_report")
    builder.add_edge("validate_final_report", END)

    return builder.compile()
