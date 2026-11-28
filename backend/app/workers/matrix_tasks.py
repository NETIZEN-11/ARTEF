import asyncio
from uuid import UUID

from celery import shared_task

from app.core.database import create_task_session_maker
from app.core.logging import get_logger
from app.domain.enums import RunStatus
from app.repositories.matrix import EvaluationMatrixRepository
from app.services.matrix_service import MatrixService

logger = get_logger(__name__)


async def _execute_matrix(matrix_id: UUID) -> None:
    task_engine, session_maker = create_task_session_maker()
    try:
        async with session_maker() as session:
            try:
                await MatrixService.from_session(session).execute_matrix(matrix_id)
                await session.commit()
            except Exception as error:
                await session.rollback()
                matrix = await EvaluationMatrixRepository(session).get(matrix_id)
                if matrix:
                    matrix.status = RunStatus.FAILED
                    await session.commit()
                logger.exception(
                    "matrix_task_failed", matrix_id=str(matrix_id), error=str(error)
                )
                raise
    finally:
        await task_engine.dispose()


@shared_task(bind=True, name="app.workers.matrix_tasks.run_matrix_evaluation")
def run_matrix_evaluation(self, matrix_id: str) -> None:
    """Execute a persisted evaluation matrix in a Celery worker."""
    logger.info("matrix_task_started", matrix_id=matrix_id)
    asyncio.run(_execute_matrix(UUID(matrix_id)))
    logger.info("matrix_task_finished", matrix_id=matrix_id)
