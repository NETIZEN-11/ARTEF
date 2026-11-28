from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_role
from app.core.exceptions import ConflictError, NotFoundError, TaskQueueUnavailableError
from app.core.logging import get_logger
from app.core.security import TokenData
from app.domain.enums import RunStatus
from app.domain.matrix import (
    EvaluationCell,
    EvaluationMatrix,
    MatrixComparisonSummary,
    MatrixConfiguration,
    MatrixExecutionSummary,
)
from app.repositories.matrix import EvaluationMatrixCellRepository, EvaluationMatrixRepository
from app.services.matrix_comparison_service import MatrixComparisonService
from app.services.matrix_service import MatrixService
from app.workers.celery_app import celery_app
from app.workers.matrix_tasks import run_matrix_evaluation

router = APIRouter()
logger = get_logger(__name__)


class EvaluationMatrixCreateRequest(BaseModel):
    name: str
    suite_id: UUID
    test_case_ids: list[UUID]
    configurations: list[MatrixConfiguration]
    description: str | None = None


def _build_matrix_service(session: AsyncSession) -> MatrixService:
    return MatrixService.from_session(session)


@router.post("", response_model=EvaluationMatrix, status_code=201, include_in_schema=False)
@router.post("/", response_model=EvaluationMatrix, status_code=201)
async def create_matrix(
    request: EvaluationMatrixCreateRequest,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Create a new evaluation matrix."""
    return await _build_matrix_service(session).create_matrix(
        name=request.name,
        suite_id=request.suite_id,
        test_case_ids=request.test_case_ids,
        configurations=request.configurations,
        description=request.description,
        created_by=UUID(current_user.sub),
    )


@router.get("", response_model=list[EvaluationMatrix], include_in_schema=False)
@router.get("/", response_model=list[EvaluationMatrix])
async def list_matrices(
    suite_id: UUID | None = None,
    status: str | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """List evaluation matrices."""
    matrix_repo = EvaluationMatrixRepository(session)
    filters = {}
    if suite_id:
        filters["suite_id"] = suite_id
    if status:
        filters["status"] = status
    matrices = await matrix_repo.list(filters=filters, skip=skip, limit=limit)
    return [EvaluationMatrix.model_validate(m) for m in matrices]


@router.get("/{matrix_id}", response_model=EvaluationMatrix)
async def get_matrix(
    matrix_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """Get evaluation matrix with cells."""
    matrix_repo = EvaluationMatrixRepository(session)
    matrix = await matrix_repo.get_with_cells(matrix_id)
    if not matrix:
        raise NotFoundError("EvaluationMatrix", str(matrix_id))
    return EvaluationMatrix.model_validate(matrix)


@router.get("/{matrix_id}/summary", response_model=MatrixExecutionSummary)
async def get_matrix_summary(
    matrix_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """Get execution summary for matrix."""
    matrix_repo = EvaluationMatrixRepository(session)
    cell_repo = EvaluationMatrixCellRepository(session)

    matrix = await matrix_repo.get_with_cells(matrix_id)
    if not matrix:
        raise NotFoundError("EvaluationMatrix", str(matrix_id))

    cells = await cell_repo.list_by_matrix(matrix_id)

    completed = sum(1 for c in cells if c.status == RunStatus.COMPLETED)
    failed = sum(1 for c in cells if c.status in (RunStatus.FAILED, RunStatus.CANCELLED))
    queued = sum(1 for c in cells if c.status == RunStatus.QUEUED)
    running = sum(1 for c in cells if c.status == RunStatus.RUNNING)

    if failed > 0 and completed + failed == len(cells):
        overall = RunStatus.FAILED
    elif completed == len(cells):
        overall = RunStatus.COMPLETED
    elif running > 0 or queued < len(cells):
        overall = RunStatus.RUNNING
    else:
        overall = RunStatus.QUEUED

    return MatrixExecutionSummary(
        matrix_id=matrix_id,
        total_cells=len(cells),
        completed_cells=completed,
        failed_cells=failed,
        queued_cells=queued,
        running_cells=running,
        overall_status=overall,
        cells=[EvaluationCell.model_validate(c) for c in cells],
    )


@router.post("/{matrix_id}/execute", response_model=EvaluationMatrix)
async def execute_matrix(
    matrix_id: UUID,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer"])),
):
    """Queue all matrix cells for execution."""
    matrix_repo = EvaluationMatrixRepository(session)
    matrix = await matrix_repo.get(matrix_id)
    if not matrix:
        raise NotFoundError("EvaluationMatrix", str(matrix_id))
    if matrix.status != RunStatus.QUEUED:
        raise ConflictError(f"Cannot execute matrix in status {matrix.status.value}")

    matrix.status = RunStatus.RUNNING
    matrix.updated_at = datetime.utcnow()
    await session.commit()

    if celery_app.conf.task_always_eager:
        background_tasks.add_task(run_matrix_evaluation, str(matrix_id))
    else:
        try:
            run_matrix_evaluation.apply_async(args=[str(matrix_id)], retry=False)
        except Exception as error:
            logger.error("matrix_dispatch_failed", matrix_id=str(matrix_id), error=str(error))
            matrix.status = RunStatus.FAILED
            await session.commit()
            raise TaskQueueUnavailableError({"matrix_id": str(matrix_id)}) from error

    matrix = await matrix_repo.get_with_cells(matrix_id)
    if not matrix:
        raise NotFoundError("EvaluationMatrix", str(matrix_id))
    return EvaluationMatrix.model_validate(matrix)


@router.get("/{matrix_id}/comparison", response_model=MatrixComparisonSummary)
async def get_matrix_comparison(
    matrix_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(
        require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])
    ),
):
    """Return side-by-side results and estimated performance metrics for a matrix."""
    comparison = await MatrixComparisonService(session).get_summary(matrix_id)
    if not comparison:
        raise NotFoundError("EvaluationMatrix", str(matrix_id))
    return comparison


@router.get("/{matrix_id}/cells", response_model=list[EvaluationCell])
async def list_matrix_cells(
    matrix_id: UUID,
    status: str | None = None,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """List cells in a matrix."""
    cell_repo = EvaluationMatrixCellRepository(session)
    cells = await cell_repo.list_by_matrix(matrix_id, status=status)
    return [EvaluationCell.model_validate(c) for c in cells]


@router.get("/{matrix_id}/cells/{cell_id}", response_model=EvaluationCell)
async def get_matrix_cell(
    matrix_id: UUID,
    cell_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """Get a specific matrix cell."""
    cell_repo = EvaluationMatrixCellRepository(session)
    cell = await cell_repo.get(cell_id)
    if not cell or cell.matrix_id != matrix_id:
        raise NotFoundError("EvaluationMatrixCell", str(cell_id))
    return EvaluationCell.model_validate(cell)
