"""The authenticated RAG evaluation API returns the shared evaluator schema."""
import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


def test_rag_evaluation_uses_the_sdk_response_contract(
    client: TestClient, login
):
    headers = login("admin")
    response = client.post(
        "/api/v1/rag/evaluate",
        headers=headers,
        json={
            "test_case_id": "rag-contract",
            "query": "What does ARTEF evaluate?",
            "answer": "ARTEF evaluates AI agents.",
            "retrieved_docs": [
                {"content": "ARTEF evaluates AI agents."},
                {"content": "Unrelated content."},
            ],
            "ground_truth_docs": ["ARTEF evaluates AI agents."],
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["test_case_id"] == "rag-contract"
    assert set(result["retrieval_result"]) == {
        "test_case_id",
        "query",
        "retrieved_docs",
        "ground_truth_docs",
        "metrics",
        "execution_time_ms",
        "errors",
    }
    assert result["retrieval_result"]["metrics"]["precision"] == 0.5
    assert result["retrieval_result"]["metrics"]["recall"] == 1.0
    assert result["generation_result"]["metrics"]["faithfulness"] == 1.0

    invalid = client.post(
        "/api/v1/rag/evaluate",
        headers=headers,
        json={
            "query": "What is in this document?",
            "answer": "No retrieval content.",
            "retrieved_docs": [{"text": "Missing required content field"}],
        },
    )
    assert invalid.status_code == 422, invalid.text
