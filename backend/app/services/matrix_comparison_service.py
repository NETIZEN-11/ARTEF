from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import ExecutionStatus, Verdict
from app.domain.matrix import (
    ComparisonCaseResult,
    MatrixComparisonSummary,
    ModelComparisonResult,
)
from app.models.cost import CostEntryModel
from app.models.matrix import EvaluationMatrix, EvaluationMatrixCell
from app.models.run import Execution, Result, Run
from app.repositories.matrix import EvaluationMatrixCellRepository, EvaluationMatrixRepository
from app.services.execution_service import ExecutionService


@dataclass
class _CaseMetrics:
    result: ComparisonCaseResult
    verdict: Verdict | None
    latency_ms: int | None
    estimated_tokens: int | None
    estimated_cost_usd: float | None
    cost_pricing_available: bool
    has_cost_data: bool
    target_agent_name: str | None


@dataclass
class _ComparisonRecords:
    runs_by_id: dict[str, Run]
    executions_by_run_case: dict[tuple[str, str], Execution]
    results_by_run_case: dict[tuple[str, str], Result]
    costs_by_run_and_case: dict[tuple[str, str], list[CostEntryModel]]


class MatrixComparisonService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.matrix_repo = EvaluationMatrixRepository(session)
        self.cell_repo = EvaluationMatrixCellRepository(session)

    async def get_summary(self, matrix_id: UUID) -> MatrixComparisonSummary | None:
        matrix = await self.matrix_repo.get(matrix_id)
        if not matrix:
            return None

        cells = await self.cell_repo.list_by_matrix(matrix_id)
        records = await self._load_records(cells)
        models = [
            self._build_model_result(index, configuration, matrix, cells, records)
            for index, configuration in enumerate(matrix.configurations)
        ]
        best_model_key = self._mark_best_model(models)

        return MatrixComparisonSummary(
            matrix_id=UUID(matrix.id),
            status=matrix.status,
            best_model_key=best_model_key,
            models=models,
        )

    async def _load_records(
        self, cells: list[EvaluationMatrixCell]
    ) -> _ComparisonRecords:
        run_ids = [str(cell.run_id) for cell in cells if cell.run_id]
        if not run_ids:
            return _ComparisonRecords({}, {}, {}, {})

        runs = (
            await self.session.execute(select(Run).where(Run.id.in_(run_ids)))
        ).unique().scalars().all()
        executions = (
            await self.session.execute(
                select(Execution).where(Execution.run_id.in_(run_ids))
            )
        ).unique().scalars().all()
        results = (
            await self.session.execute(select(Result).where(Result.run_id.in_(run_ids)))
        ).unique().scalars().all()
        costs = (
            await self.session.execute(
                select(CostEntryModel).where(
                    CostEntryModel.run_id.in_(run_ids),
                    CostEntryModel.category == "llm_inference",
                )
            )
        ).scalars().all()

        costs_by_run_and_case: dict[tuple[str, str], list[CostEntryModel]] = {}
        for cost in costs:
            key = (str(cost.run_id), str(cost.test_case_id))
            costs_by_run_and_case.setdefault(key, []).append(cost)

        return _ComparisonRecords(
            runs_by_id={str(run.id): run for run in runs},
            executions_by_run_case={
                (str(execution.run_id), str(execution.test_case_id)): execution
                for execution in executions
            },
            results_by_run_case={
                (str(result.run_id), str(result.test_case_id)): result
                for result in results
            },
            costs_by_run_and_case=costs_by_run_and_case,
        )

    def _build_case_metrics(
        self, cell: EvaluationMatrixCell, records: _ComparisonRecords
    ) -> _CaseMetrics:
        run_key = str(cell.run_id) if cell.run_id else ""
        case_key = str(cell.test_case_id)
        run = records.runs_by_id.get(run_key)
        execution = records.executions_by_run_case.get((run_key, case_key))
        result = records.results_by_run_case.get((run_key, case_key))
        cost_entries = records.costs_by_run_and_case.get((run_key, case_key), [])

        estimated_tokens = sum(entry.total_tokens or 0 for entry in cost_entries)
        estimated_cost = sum(entry.cost_usd or 0.0 for entry in cost_entries)
        pricing_available = bool(cost_entries) and not any(
            entry.total_tokens and not entry.cost_usd for entry in cost_entries
        )
        latency = (
            execution.latency_ms
            if execution and execution.status == ExecutionStatus.COMPLETED
            else None
        )
        test_case = cell.test_case
        response_text = (
            ExecutionService._response_text(execution.target_response)
            if execution and execution.target_response is not None
            else None
        )
        case_result = ComparisonCaseResult(
            test_case_id=UUID(cell.test_case_id),
            test_case_label=test_case.test_case_id if test_case else case_key,
            input=test_case.input if test_case else "",
            verdict=result.verdict if result else None,
            confidence=result.confidence if result else None,
            response=response_text,
            latency_ms=latency,
            estimated_tokens=estimated_tokens if cost_entries else None,
            estimated_cost_usd=estimated_cost if pricing_available else None,
            error=cell.error_message or (execution.error if execution else None),
        )
        return _CaseMetrics(
            result=case_result,
            verdict=result.verdict if result else None,
            latency_ms=latency,
            estimated_tokens=estimated_tokens if cost_entries else None,
            estimated_cost_usd=estimated_cost if pricing_available else None,
            cost_pricing_available=pricing_available,
            has_cost_data=bool(cost_entries),
            target_agent_name=run.target_agent.name if run and run.target_agent else None,
        )

    def _build_model_result(
        self,
        index: int,
        configuration: dict[str, Any],
        matrix: EvaluationMatrix,
        cells: list[EvaluationMatrixCell],
        records: _ComparisonRecords,
    ) -> ModelComparisonResult:
        matching_cells = [cell for cell in cells if cell.configuration == configuration]
        case_metrics = [self._build_case_metrics(cell, records) for cell in matching_cells]
        verdicts = [case.verdict for case in case_metrics]
        completed = sum(verdict is not None for verdict in verdicts)
        passed = sum(verdict == Verdict.PASS for verdict in verdicts)
        failed = sum(verdict == Verdict.FAIL for verdict in verdicts)
        inconclusive = sum(verdict == Verdict.INCONCLUSIVE for verdict in verdicts)
        total_cases = len(matrix.test_case_ids)
        total_tokens = sum(case.estimated_tokens or 0 for case in case_metrics)
        total_cost = sum(case.estimated_cost_usd or 0.0 for case in case_metrics)
        has_cost_data = any(case.has_cost_data for case in case_metrics)
        pricing_available = has_cost_data and all(
            case.cost_pricing_available for case in case_metrics if case.verdict is not None
        )
        latencies = [
            case.latency_ms for case in case_metrics if case.latency_ms is not None
        ]

        return ModelComparisonResult(
            configuration_key=f"config-{index + 1}",
            model_id=configuration.get("model_id", "unknown"),
            model_provider=configuration.get("model_provider", "unknown"),
            target_agent_id=(
                UUID(configuration["target_agent_id"])
                if configuration.get("target_agent_id")
                else None
            ),
            target_agent_name=next(
                (case.target_agent_name for case in case_metrics if case.target_agent_name),
                None,
            ),
            total_cases=total_cases,
            completed_cases=completed,
            passed_count=passed,
            failed_count=failed,
            inconclusive_count=inconclusive,
            pass_rate=(passed / total_cases * 100) if total_cases else None,
            average_latency_ms=(sum(latencies) / len(latencies)) if latencies else None,
            estimated_tokens=total_tokens if any(
                case.estimated_tokens is not None for case in case_metrics
            ) else None,
            estimated_cost_usd=total_cost if pricing_available else None,
            cost_pricing_available=pricing_available,
            results=[case.result for case in case_metrics],
        )

    @staticmethod
    def _mark_best_model(models: list[ModelComparisonResult]) -> str | None:
        if not models or not all(
            model.completed_cases == model.total_cases and model.pass_rate is not None
            for model in models
        ):
            return None

        ranked = sorted(
            models,
            key=lambda model: (
                -(model.pass_rate or 0.0),
                model.average_latency_ms
                if model.average_latency_ms is not None
                else float("inf"),
                model.estimated_cost_usd
                if model.cost_pricing_available and model.estimated_cost_usd is not None
                else float("inf"),
                model.configuration_key,
            ),
        )
        ranked[0].is_best = True
        return ranked[0].configuration_key
