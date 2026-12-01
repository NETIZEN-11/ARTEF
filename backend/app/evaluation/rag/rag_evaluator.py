from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.evaluation.rag.generation_evaluator import (
    GenerationEvaluationResult,
    GenerationEvaluator,
)
from app.evaluation.rag.retrieval_evaluator import (
    RetrievalEvaluationResult,
    RetrievalEvaluator,
)
from app.rag.retriever import Retriever


@dataclass
class RAGEvaluationResult:
    test_case_id: str
    query: str
    answer: str
    retrieved_docs: list[dict[str, Any]]
    ground_truth_docs: list[str]
    retrieval_result: RetrievalEvaluationResult
    generation_result: GenerationEvaluationResult
    overall_score: float
    execution_time_ms: int
    errors: list[str]


class RAGEvaluator:
    def __init__(self, retriever: Retriever | None = None):
        self.retrieval_evaluator = RetrievalEvaluator(retriever)
        self.generation_evaluator = GenerationEvaluator()

    async def evaluate(
        self,
        test_case_id: str,
        query: str,
        answer: str,
        retrieved_docs: list[dict[str, Any]],
        ground_truth_docs: list[str] | None = None,
    ) -> RAGEvaluationResult:
        start_time = datetime.now(UTC)
        ground_truth = ground_truth_docs or []
        context = [str(document.get("content") or "") for document in retrieved_docs]

        retrieval_result = await self.retrieval_evaluator.evaluate(
            test_case_id=test_case_id,
            query=query,
            retrieved_docs=retrieved_docs,
            ground_truth_docs=ground_truth,
        )
        generation_result = await self.generation_evaluator.evaluate(
            test_case_id=test_case_id,
            query=query,
            answer=answer,
            context=context,
        )

        elapsed = datetime.now(UTC) - start_time
        errors = retrieval_result.errors + generation_result.errors
        overall_score = (
            retrieval_result.metrics.f1_score * 0.4
            + generation_result.metrics.faithfulness * 0.6
        )

        return RAGEvaluationResult(
            test_case_id=test_case_id,
            query=query,
            answer=answer,
            retrieved_docs=retrieved_docs,
            ground_truth_docs=ground_truth,
            retrieval_result=retrieval_result,
            generation_result=generation_result,
            overall_score=overall_score,
            execution_time_ms=int(elapsed.total_seconds() * 1000),
            errors=errors,
        )
