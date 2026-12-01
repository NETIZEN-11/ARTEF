import json
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.domain.enums import AgentStatus, RunStatus
from app.domain.matrix import (
    EvaluationCell,
    EvaluationMatrix,
    MatrixConfiguration,
    MatrixExecutionSummary,
)
from app.evaluation.gate.evaluator import GateEvaluator
from app.evaluation.regression.detector import RegressionDetector
from app.evaluation.severity.classifier import SeverityClassifier
from app.models.matrix import EvaluationMatrix as EvaluationMatrixModel
from app.models.matrix import EvaluationMatrixCell as EvaluationMatrixCellModel
from app.models.run import Run
from app.providers.llm import LLMProviderFactory
from app.repositories.agents import TargetAgentRepository
from app.repositories.baselines import (
    BaselineItemRepository,
    BaselineRepository,
    RegressionRepository,
    ReviewQueueRepository,
)
from app.repositories.matrix import EvaluationMatrixCellRepository, EvaluationMatrixRepository
from app.repositories.runs import RunRepository
from app.repositories.suites import TestCaseRepository, TestSuiteRepository
from app.services.execution_service import ExecutionService
from app.services.scoring_service import MockScoringService, ScoringService

settings = get_settings()
logger = get_logger(__name__)


def get_scoring_service():
    if settings.EVAL_MODE == "local" or settings.DEV_MOCK_JUDGE:
        return MockScoringService
    return ScoringService


class MatrixService:
    @classmethod
    def from_session(cls, session: AsyncSession) -> "MatrixService":
        """Build the service with the repositories required by matrix workflows."""
        return cls(
            EvaluationMatrixRepository(session),
            EvaluationMatrixCellRepository(session),
            RunRepository(session),
            TestSuiteRepository(session),
            TestCaseRepository(session),
            TargetAgentRepository(session),
            BaselineRepository(session),
            BaselineItemRepository(session),
            RegressionRepository(session),
            ReviewQueueRepository(session),
        )

    def __init__(
        self,
        matrix_repo: EvaluationMatrixRepository,
        cell_repo: EvaluationMatrixCellRepository,
        run_repo: RunRepository,
        suite_repo: TestSuiteRepository,
        case_repo: TestCaseRepository,
        agent_repo: TargetAgentRepository,
        baseline_repo: BaselineRepository,
        baseline_item_repo: BaselineItemRepository,
        regression_repo: RegressionRepository,
        review_repo: ReviewQueueRepository,
    ):
        self.matrix_repo = matrix_repo
        self.cell_repo = cell_repo
        self.run_repo = run_repo
        self.suite_repo = suite_repo
        self.case_repo = case_repo
        self.agent_repo = agent_repo
        self.baseline_repo = baseline_repo
        self.baseline_item_repo = baseline_item_repo
        self.regression_repo = regression_repo
        self.review_repo = review_repo

    async def create_matrix(
        self,
        name: str,
        suite_id: UUID | str,
        test_case_ids: list[UUID | str],
        configurations: list[MatrixConfiguration],
        description: str | None = None,
        created_by: UUID | str | None = None,
    ) -> EvaluationMatrix:
        """Create a new evaluation matrix."""
        if not name.strip() or len(name) > 200:
            raise ValidationError("Matrix name must contain 1-200 characters")
        if not test_case_ids:
            raise ValidationError("At least one test case is required")
        if len(test_case_ids) > 500:
            raise ValidationError("Too many test cases (max 500)")
        if not configurations:
            raise ValidationError("At least one configuration is required")
        if len(configurations) > 20:
            raise ValidationError("Too many configurations (max 20)")
        if len(test_case_ids) * len(configurations) > 2000:
            raise ValidationError("Matrix too large (max 2000 cells)")
        if len({str(case_id) for case_id in test_case_ids}) != len(test_case_ids):
            raise ValidationError("Duplicate test case IDs are not allowed")
        configuration_keys = {
            json.dumps(configuration.model_dump(mode="json"), sort_keys=True)
            for configuration in configurations
        }
        if len(configuration_keys) != len(configurations):
            raise ValidationError("Duplicate matrix configurations are not allowed")

        suite = await self.suite_repo.get(suite_id)
        if not suite:
            raise NotFoundError("TestSuite", str(suite_id))

        for tc_id in test_case_ids:
            tc = await self.case_repo.get(tc_id)
            if not tc or str(tc.suite_id) != str(suite_id):
                raise ValidationError(f"Test case {tc_id} not found in suite {suite_id}")

        for config in configurations:
            if config.execution_mode == "provider":
                if config.target_agent_id:
                    raise ValidationError(
                        "Provider execution cannot also specify a target agent"
                    )
                LLMProviderFactory.resolve_configuration(config.model_provider)
            elif config.target_agent_id:
                agent = await self.agent_repo.get(config.target_agent_id)
                if (
                    not agent
                    or not agent.allowed
                    or agent.status != AgentStatus.ACTIVE
                ):
                    raise ValidationError(
                        f"Target agent {config.target_agent_id} is missing or not enabled"
                    )

            if config.prompt_version_id:
                from app.repositories.settings import PromptVersionRepository
                prompt_repo = PromptVersionRepository(self.matrix_repo.session)
                prompt = await prompt_repo.get(config.prompt_version_id)
                if not prompt:
                    raise ValidationError(f"Prompt version {config.prompt_version_id} not found")

        matrix = EvaluationMatrixModel(
            name=name,
            description=description,
            suite_id=suite_id,
            suite_version=suite.version,
            test_case_ids=[str(tc_id) for tc_id in test_case_ids],
            configurations=[c.model_dump(mode="json") for c in configurations],
            created_by=created_by,
        )

        matrix = await self.matrix_repo.create(matrix)

        cells = []
        for tc_id in test_case_ids:
            for config in configurations:
                cell = EvaluationMatrixCellModel(
                    matrix_id=matrix.id,
                    test_case_id=tc_id,
                    configuration=config.model_dump(mode="json"),
                )
                cells.append(cell)

        for cell in cells:
            await self.cell_repo.create(cell)

        matrix.total_cells = len(cells)
        await self.matrix_repo.session.flush()
        matrix_id = UUID(matrix.id)
        matrix = await self.matrix_repo.get_with_cells(matrix_id)
        if not matrix:
            raise NotFoundError("EvaluationMatrix", str(matrix_id))

        logger.info("matrix_created", matrix_id=str(matrix.id), total_cells=len(cells))
        return EvaluationMatrix.model_validate(matrix)

    async def get_matrix(self, matrix_id: UUID) -> EvaluationMatrix | None:
        """Get matrix with cells."""
        matrix_model = await self.matrix_repo.get_with_cells(matrix_id)
        if not matrix_model:
            return None
        return EvaluationMatrix.model_validate(matrix_model)

    async def get_matrix_summary(self, matrix_id: UUID) -> MatrixExecutionSummary | None:
        """Get execution summary for matrix."""
        matrix = await self.get_matrix(matrix_id)
        if not matrix:
            return None

        cells = await self.cell_repo.list_by_matrix(matrix_id)

        completed = sum(1 for c in cells if c.status == RunStatus.COMPLETED)
        failed = sum(1 for c in cells if c.status in (RunStatus.FAILED, RunStatus.CANCELLED))
        queued = sum(1 for c in cells if c.status == RunStatus.QUEUED)
        running = sum(1 for c in cells if c.status == RunStatus.RUNNING)

        if len(cells) == 0:
            overall = RunStatus.COMPLETED
        elif completed + failed == len(cells):
            overall = RunStatus.FAILED if failed > 0 else RunStatus.COMPLETED
        elif running > 0:
            overall = RunStatus.RUNNING
        elif completed > 0 or failed > 0:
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

    async def execute_matrix(self, matrix_id: UUID) -> EvaluationMatrix:
        """Execute all cells in the matrix."""
        matrix = await self.matrix_repo.get_with_cells(matrix_id)
        if not matrix:
            raise NotFoundError("EvaluationMatrix", str(matrix_id))

        matrix.status = RunStatus.RUNNING
        matrix.updated_at = datetime.utcnow()
        await self.matrix_repo.session.flush()

        cells = await self.cell_repo.list_by_matrix(matrix_id)

        cells_by_configuration: dict[str, list[EvaluationMatrixCellModel]] = {}
        for cell in cells:
            if cell.status == RunStatus.QUEUED:
                key = json.dumps(cell.configuration, sort_keys=True)
                cells_by_configuration.setdefault(key, []).append(cell)

        for configuration_cells in cells_by_configuration.values():
            for cell in configuration_cells:
                cell.status = RunStatus.RUNNING
                cell.started_at = datetime.utcnow()
                cell.updated_at = datetime.utcnow()
            await self.cell_repo.session.flush()
            try:
                await self._execute_configuration(configuration_cells, matrix)
            except Exception as e:
                logger.error(
                    "matrix_configuration_failed",
                    matrix_id=str(matrix.id),
                    configuration=configuration_cells[0].configuration,
                    error=str(e),
                )
                for cell in configuration_cells:
                    cell.status = RunStatus.FAILED
                    cell.completed_at = datetime.utcnow()
                    cell.error_message = str(e)[:2000]
                    cell.updated_at = datetime.utcnow()
                await self.cell_repo.session.flush()
                continue

        completed = sum(1 for c in cells if c.status == RunStatus.COMPLETED)
        failed = sum(1 for c in cells if c.status in (RunStatus.FAILED, RunStatus.CANCELLED))

        matrix.completed_cells = completed
        matrix.failed_cells = failed

        if len(cells) == 0:
            matrix.status = RunStatus.COMPLETED
        elif completed + failed == len(cells):
            matrix.status = RunStatus.FAILED if failed > 0 else RunStatus.COMPLETED
        else:
            matrix.status = RunStatus.RUNNING

        matrix.updated_at = datetime.utcnow()
        await self.matrix_repo.session.flush()
        logger.info("matrix_executed", matrix_id=str(matrix_id), completed=completed, failed=failed)
        return EvaluationMatrix.model_validate(matrix)

    async def _execute_configuration(
        self,
        cells: list[EvaluationMatrixCellModel],
        matrix: EvaluationMatrixModel,
    ) -> None:
        """Run the full suite once for one model configuration."""
        config = cells[0].configuration
        try:
            agent = None
            if config.get("execution_mode", "target_agent") == "provider":
                LLMProviderFactory.resolve_configuration(config["model_provider"])
            else:
                agent_id = UUID(config["target_agent_id"]) if config.get("target_agent_id") else None
                if not agent_id:
                    agents = await self.agent_repo.list_usable()
                    if not agents:
                        raise ValidationError(
                            "No target agent configured for matrix cell: set 'target_agent_id' "
                            "in the cell configuration or register an active target agent"
                        )
                    agent_id = agents[0].id

                agent = await self.agent_repo.get(agent_id)
                if not agent:
                    raise NotFoundError("TargetAgent", str(agent_id))
                if not agent.allowed or agent.status != AgentStatus.ACTIVE:
                    raise ValidationError(f"Target agent {agent_id} is not enabled")

            run = Run(
                target_agent_id=agent.id if agent else None,
                suite_id=matrix.suite_id,
                suite_version=matrix.suite_version,
                framework_version=settings.APP_VERSION,
                model_versions={config.get("model_provider", ""): config.get("model_id", "")},
                prompt_versions={},
                config_snapshot={
                    "matrix_id": str(matrix.id),
                    "cell_ids": [str(cell.id) for cell in cells],
                    "test_case_ids": [str(cell.test_case_id) for cell in cells],
                    "configuration": config,
                },
                matrix_id=matrix.id,
                created_by=matrix.created_by,
            )
            run = await self.run_repo.create(run)

            for cell in cells:
                cell.run_id = run.id
            await self.cell_repo.session.flush()

            from app.repositories.runs import ExecutionRepository, ResultRepository

            exec_repo = ExecutionRepository(self.cell_repo.session)
            result_repo = ResultRepository(self.cell_repo.session)

            execution_service = ExecutionService(
                self.run_repo, exec_repo, result_repo, self.agent_repo, self.case_repo
            )
            await execution_service.execute_run(run.id)

            ScoringServiceClass = get_scoring_service()
            scoring_service = ScoringServiceClass(exec_repo, result_repo, self.case_repo)
            await scoring_service.score_run(run.id)

            baseline = await self.baseline_repo.get_active_for_suite(matrix.suite_id)
            if baseline and settings.REGRESSION_DETECTION_ENABLED:
                detector = RegressionDetector(
                    result_repo, self.baseline_repo, self.baseline_item_repo, self.regression_repo
                )
                findings = await detector.detect_regressions(run.id, baseline.id)

                classifier = SeverityClassifier(self.case_repo)
                for finding in findings:
                    classification = await classifier.classify(finding)
                    finding.severity = classification.level

                gate_evaluator = GateEvaluator(self.run_repo, result_repo, self.regression_repo)
                gate_result = await gate_evaluator.evaluate(run.id)

                if gate_result.decision in ("BLOCK", "FAIL"):
                    for finding in findings:
                        if finding.severity.value in ("critical", "high"):
                            regression = await self.regression_repo.get_by_run_and_test_case(
                                run.id, finding.test_case_id
                            )
                            if not regression:
                                continue
                            await self.review_repo.create_review(
                                regression_id=regression.id,
                                run_id=run.id,
                                severity=finding.severity,
                                confidence=0.8,
                                category="regression",
                            )

            for cell in cells:
                cell.status = RunStatus.COMPLETED
                cell.completed_at = datetime.utcnow()
                cell.updated_at = datetime.utcnow()

        except Exception as e:
            logger.error(
                "matrix_configuration_execution_failed",
                matrix_id=str(matrix.id),
                error=str(e),
            )
            raise

        finally:
            await self.cell_repo.session.flush()
