from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import RunStatus, Verdict


class MatrixConfiguration(BaseModel):
    """Configuration for a single evaluation cell.
    
    Supports the full ARTEF evaluation matrix:
    Test Case × Model × Prompt Version × Provider × Dataset
    """
    model_id: str = Field(min_length=1, max_length=100)
    model_provider: str = Field(min_length=1, max_length=100)
    execution_mode: Literal["target_agent", "provider"] = "target_agent"
    target_agent_id: UUID | None = None
    model_parameters: dict[str, Any] = Field(default_factory=dict)

    prompt_version_id: UUID | None = None
    prompt_variables: dict[str, Any] = Field(default_factory=dict)

    dataset_id: UUID | None = None
    dataset_version: int | None = None
    dataset_split: str | None = None  # train, val, test

    provider_config: dict[str, Any] = Field(default_factory=dict)

    judge_config: dict[str, Any] | None = None
    redteam_config: dict[str, Any] | None = None

    max_retries: int = 3
    timeout_seconds: int = Field(default=300, ge=1, le=300)

    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvaluationCell(BaseModel):
    """A single cell in the evaluation matrix: TestCase × Configuration."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(default_factory=uuid4)
    matrix_id: UUID
    test_case_id: UUID
    configuration: MatrixConfiguration
    run_id: UUID | None = None
    status: RunStatus = RunStatus.QUEUED
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class EvaluationMatrix(BaseModel):
    """Evaluation matrix combining test cases with configurations."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(default_factory=uuid4)
    name: str
    description: str | None = None
    suite_id: UUID
    suite_version: int
    test_case_ids: list[UUID]
    configurations: list[MatrixConfiguration]
    cells: list[EvaluationCell] = Field(default_factory=list)
    status: RunStatus = RunStatus.QUEUED
    total_cells: int = 0
    completed_cells: int = 0
    failed_cells: int = 0
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    created_by: UUID | None = None

    def build_cells(self) -> list[EvaluationCell]:
        """Build all cells from test cases Ã— configurations."""
        cells = []
        for test_case_id in self.test_case_ids:
            for config in self.configurations:
                cell = EvaluationCell(
                    matrix_id=self.id,
                    test_case_id=test_case_id,
                    configuration=config,
                )
                cells.append(cell)
        self.cells = cells
        self.total_cells = len(cells)
        return cells


class MatrixExecutionSummary(BaseModel):
    """Summary of matrix execution."""
    matrix_id: UUID
    total_cells: int
    completed_cells: int
    failed_cells: int
    queued_cells: int
    running_cells: int
    overall_status: RunStatus
    cells: list[EvaluationCell]


class ComparisonCaseResult(BaseModel):
    test_case_id: UUID
    test_case_label: str
    input: str
    verdict: Verdict | None = None
    confidence: float | None = None
    response: str | None = None
    latency_ms: int | None = None
    estimated_tokens: int | None = None
    estimated_cost_usd: float | None = None
    error: str | None = None


class ModelComparisonResult(BaseModel):
    configuration_key: str
    model_id: str
    model_provider: str
    target_agent_id: UUID | None = None
    target_agent_name: str | None = None
    total_cases: int
    completed_cases: int
    passed_count: int
    failed_count: int
    inconclusive_count: int
    pass_rate: float | None = None
    average_latency_ms: float | None = None
    estimated_tokens: int | None = None
    estimated_cost_usd: float | None = None
    cost_pricing_available: bool
    is_best: bool = False
    results: list[ComparisonCaseResult] = Field(default_factory=list)


class MatrixComparisonSummary(BaseModel):
    matrix_id: UUID
    status: RunStatus
    best_model_key: str | None = None
    models: list[ModelComparisonResult]
