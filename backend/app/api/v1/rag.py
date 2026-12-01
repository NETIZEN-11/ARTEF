from dataclasses import asdict

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.core.security import TokenData, require_role
from app.evaluation.rag.rag_evaluator import RAGEvaluator

router = APIRouter()


class RetrievedDocument(BaseModel):
    model_config = ConfigDict(extra="allow")

    content: str = Field(min_length=1, max_length=20_000)


class RAGEvaluateRequest(BaseModel):
    test_case_id: str = Field(default="rag-evaluation", min_length=1, max_length=200)
    query: str = Field(min_length=1, max_length=4_096)
    answer: str = Field(min_length=1, max_length=32_000)
    retrieved_docs: list[RetrievedDocument] = Field(default_factory=list, max_length=100)
    ground_truth_docs: list[str] = Field(default_factory=list, max_length=100)


@router.post("/evaluate")
async def evaluate_rag(
    request: RAGEvaluateRequest,
    _current_user: TokenData = Depends(
        require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])
    ),
):
    result = await RAGEvaluator().evaluate(
        test_case_id=request.test_case_id,
        query=request.query,
        answer=request.answer,
        retrieved_docs=[document.model_dump() for document in request.retrieved_docs],
        ground_truth_docs=request.ground_truth_docs,
    )
    return asdict(result)
