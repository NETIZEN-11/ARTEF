import pytest

from app.evaluation.rag.rag_evaluator import RAGEvaluator
from app.evaluation.rag.retrieval_evaluator import RetrievalEvaluator
from app.models.mcp_config import MCPConfig


def test_mcp_config_model_defaults():
    config = MCPConfig(
        name="default",
        endpoint_url="https://mcp.example.test",
        model_provider="openai",
        guardrail_enabled=True,
        rate_limit=100,
        timeout_seconds=30,
    )

    assert config.name == "default"
    assert config.guardrail_enabled is True
    assert config.timeout_seconds == 30


@pytest.mark.asyncio
async def test_rag_evaluator_returns_bounded_metrics():
    result = await RAGEvaluator().evaluate(
        test_case_id="rag-test",
        query="What is ARTEF?",
        answer="ARTEF evaluates AI agents.",
        retrieved_docs=[{"content": "ARTEF evaluates AI agents."}],
        ground_truth_docs=["ARTEF evaluates AI agents."],
    )

    assert result.overall_score >= 0.0
    assert result.overall_score <= 1.0
    assert result.retrieval_result.metrics.precision == 1.0


@pytest.mark.asyncio
async def test_retrieval_recall_counts_unique_ground_truth_documents():
    result = await RetrievalEvaluator().evaluate(
        test_case_id="duplicate-retrieval",
        query="ARTEF",
        retrieved_docs=[
            {"content": "ARTEF evaluates agents."},
            {"content": "ARTEF evaluates agents. Extra context."},
        ],
        ground_truth_docs=["ARTEF evaluates agents."],
    )

    assert result.metrics.precision == 1.0
    assert result.metrics.recall == 1.0
    assert result.metrics.f1_score == 1.0
