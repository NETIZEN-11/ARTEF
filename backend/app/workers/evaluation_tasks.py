import asyncio
from datetime import datetime
from uuid import UUID

from celery import shared_task
from sqlalchemy import select

from app.core.database import create_task_session_maker
from app.core.database import get_async_session
from app.core.logging import get_logger
from app.core.config import get_settings
from app.monitoring import security_monitor
from app.domain.enums import RunStatus
from app.models.run import Run
from app.repositories.runs import RunRepository
from app.repositories.baselines import AuditLogRepository
from app.services.pipeline_service import (
    EvaluationPipeline,
    get_scoring_service_class,
    mark_run_failed,
)

logger = get_logger(__name__)


def get_scoring_service():
    return get_scoring_service_class()


async def _evaluate(run_uuid: UUID) -> str | None:
    task_engine, session_maker = create_task_session_maker()
    try:
        async with session_maker() as session:
            try:
                gate_result = await EvaluationPipeline(session).run(run_uuid)
            except Exception as e:
                logger.exception("evaluation_task_failed", run_id=str(run_uuid), error=str(e))
                await session.rollback()
                await mark_run_failed(session, run_uuid, f"Pipeline error: {e}")
                await security_monitor.check_usage(session)
                return None
            await security_monitor.check_usage(session)
            return gate_result.decision if gate_result else None
    finally:
        await task_engine.dispose()


@shared_task(bind=True)
def run_evaluation(self, run_id: str):
    """Run the full pipeline for one run. Not auto-retried: a retry would duplicate results."""
    logger.info("evaluation_task_started", run_id=run_id)
    decision = asyncio.run(_evaluate(UUID(run_id)))
    logger.info("evaluation_task_finished", run_id=run_id, gate_decision=decision)
    return decision


@shared_task(bind=True, max_retries=2, default_retry_delay=30)
def run_seeded_regression_benchmark(self):
    logger.info("seeded_regression_benchmark_started")

    async def _run():
        from scripts.run_seeded_regression import run_seeded_regression

        result = await run_seeded_regression()
        logger.info("seeded_regression_benchmark_completed", result=result)
        return result

    return asyncio.run(_run())


@shared_task
def cleanup_old_runs(days: int = 365):
    logger.info("cleanup_old_runs_started", days=days)

    async def _run():
        cutoff = datetime.utcnow().replace(microsecond=0)
        from datetime import timedelta

        cutoff = cutoff - timedelta(days=max(days, 1))
        async with get_async_session() as session:
            run_count = await RunRepository(session).delete_old_runs(cutoff)
            audit_count = await AuditLogRepository(session).delete_old_logs(
                cutoff
            )
            logger.info(
                "cleanup_old_runs_completed",
                deleted_runs=run_count,
                deleted_audit_logs=audit_count,
            )
            return {"deleted_runs": run_count, "deleted_audit_logs": audit_count}

    return asyncio.run(_run())


@shared_task
def check_cost_limits():
    logger.info("cost_limit_check_started")

    async def _run():
        settings = get_settings()
        async with get_async_session() as session:
            result = await session.execute(
                select(Run).where(
                    Run.status.in_(
                        [
                            RunStatus.QUEUED,
                            RunStatus.RUNNING,
                            RunStatus.SCORING,
                            RunStatus.DIFFING,
                        ]
                    ),
                    Run.total_cost_usd > settings.COST_PER_RUN_LIMIT_USD,
                )
            )
            exceeded = list(result.scalars().all())
            for run in exceeded:
                run.status = RunStatus.FAILED
                run.error_message = (
                    f"Run cost limit exceeded: ${run.total_cost_usd:.2f} "
                    f"> ${settings.COST_PER_RUN_LIMIT_USD:.2f}"
                )
                run.completed_at = datetime.utcnow()
            await session.flush()
            logger.info(
                "cost_limit_check_completed",
                exceeded_runs=len(exceeded),
            )
            return {"exceeded_runs": len(exceeded)}

    return asyncio.run(_run())
