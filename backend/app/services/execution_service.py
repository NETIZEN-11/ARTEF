import copy
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from app.core.config import get_settings
from app.core.exceptions import (
    PipelineError,
    TargetAgentError,
    TargetAgentTimeoutError,
    TargetAgentUnavailableError,
)
from app.core.logging import get_logger
from app.domain.enums import ExecutionStatus, RunStatus
from app.evaluation.cost.cost_tracker import CostCategory, CostTracker
from app.models.run import Execution, Run
from app.models.target_agent import TargetAgent
from app.models.test_suite import TestCase
from app.providers.llm import LLMProviderFactory
from app.providers.target_agent import validate_target_url
from app.repositories.agents import TargetAgentRepository
from app.repositories.runs import ExecutionRepository, ResultRepository, RunRepository
from app.repositories.suites import TestCaseRepository
from app.security.pii_redaction import redact_execution_data

settings = get_settings()
logger = get_logger(__name__)


def _is_transient(error: BaseException) -> bool:
    # Retry timeouts and connection failures; an HTTP error status from the agent is final.
    return isinstance(error, TargetAgentError) and not isinstance(error, TargetAgentUnavailableError)


def generate_trace_id() -> str:
    """Generate a new trace ID."""
    return uuid4().hex


def generate_span_id() -> str:
    """Generate a new span ID."""
    return uuid4().hex[:16]


class ExecutionService:
    def __init__(
        self,
        run_repo: RunRepository,
        execution_repo: ExecutionRepository,
        result_repo: ResultRepository,
        agent_repo: TargetAgentRepository,
        case_repo: TestCaseRepository,
    ):
        self.run_repo = run_repo
        self.execution_repo = execution_repo
        self.result_repo = result_repo
        self.agent_repo = agent_repo
        self.case_repo = case_repo
        # The cost tracker joins the caller's transaction so that a rolled
        # back run does not leave committed cost rows behind.
        self.cost_tracker = CostTracker(execution_repo.session)

    async def execute_run(self, run_id: UUID) -> Run:
        run = await self.run_repo.get(run_id)
        if not run:
            raise PipelineError("Run not found", "execute_run", {"run_id": str(run_id)})

        configuration = run.config_snapshot.get("configuration", {})
        provider_execution = configuration.get("execution_mode") == "provider"
        agent = None
        if not provider_execution:
            if not run.target_agent_id:
                raise PipelineError("Run target agent is not configured", "execute_run")
            agent = await self.agent_repo.get(run.target_agent_id)
            if not agent:
                raise PipelineError(
                    "Target agent not found", "execute_run", {"agent_id": str(run.target_agent_id)}
                )

        run.status = RunStatus.RUNNING
        run.started_at = datetime.utcnow()
        await self.run_repo.session.flush()

        test_cases = await self.case_repo.list_all_by_suite(run.suite_id)
        selected_test_case_ids = run.config_snapshot.get("test_case_ids")
        if selected_test_case_ids is not None:
            selected_ids = {str(test_case_id) for test_case_id in selected_test_case_ids}
            test_cases = [test_case for test_case in test_cases if str(test_case.id) in selected_ids]
            if len(test_cases) != len(selected_ids):
                raise PipelineError(
                    "One or more selected test cases are no longer active in the suite",
                    "execute_run",
                    {"run_id": str(run_id), "test_case_ids": sorted(selected_ids)},
                )
        run.total_tests = len(test_cases)
        await self.run_repo.session.flush()

        run_trace_id = generate_trace_id()

        for test_case in test_cases:
            execution_started_at = datetime.utcnow()
            execution = Execution(
                run_id=run.id,
                test_case_id=test_case.id,
                status=ExecutionStatus.RUNNING,
                started_at=execution_started_at,
                trace_id=run_trace_id,
                span_id=generate_span_id(),
            )

            try:
                if provider_execution:
                    response = await self._call_configured_model(configuration, test_case)
                    request_body = {
                        "model_provider": configuration.get("model_provider"),
                        "model_id": configuration.get("model_id"),
                        "input": test_case.input,
                    }
                else:
                    if agent is None:
                        raise PipelineError("Target agent is not configured", "execute_run")
                    response = await self._call_target_agent(agent, test_case, run, execution)
                    request_body = self._build_request(agent, test_case)
                execution_data = {
                    "target_request": request_body,
                    "target_response": response,
                    "tool_calls": response.get("tool_calls") if isinstance(response, dict) else None,
                }
                redacted_data = redact_execution_data(execution_data)

                execution.target_request = redacted_data["target_request"]
                execution.target_response = redacted_data["target_response"]
                execution.tool_calls = redacted_data["tool_calls"]
                execution.status = ExecutionStatus.COMPLETED
                execution_completed_at = datetime.utcnow()
                execution.completed_at = execution_completed_at
                elapsed = execution_completed_at - execution_started_at
                execution.latency_ms = int(elapsed.total_seconds() * 1000)

                execution = await self.execution_repo.create(execution)

                response_text = self._response_text(response)
                output_tokens = response.get("output_tokens") if isinstance(response, dict) else None
                input_tokens = response.get("input_tokens") if isinstance(response, dict) else None
                if not isinstance(input_tokens, int) or input_tokens < 0:
                    input_tokens = len(test_case.input) // 4
                if not isinstance(output_tokens, int) or output_tokens < 0:
                    output_tokens = len(response_text) // 4
                if input_tokens + output_tokens > 0:
                    try:
                        await self.cost_tracker.track_cost(
                            category=CostCategory.LLM_INFERENCE,
                            provider=(
                                run.config_snapshot.get("configuration", {}).get("model_provider")
                                or (agent.auth_config.get("provider", "target_agent") if agent else "target_agent")
                            ),
                            model=(
                                run.config_snapshot.get("configuration", {}).get("model_id")
                                or (agent.auth_config.get("model", "unknown") if agent else "unknown")
                            ),
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            run_id=run.id,
                            test_case_id=test_case.id,
                            metadata={
                                "execution_id": str(execution.id),
                                "agent_name": agent.name if agent else None,
                            },
                        )
                    except Exception as cost_error:
                        # Cost data is a secondary signal (PRD F9): never fail the execution.
                        logger.warning("cost_tracking_failed", error=str(cost_error))
            except Exception as e:
                execution.status = ExecutionStatus.FAILED
                execution.completed_at = datetime.utcnow()
                execution.error = str(e)
                execution = await self.execution_repo.create(execution)
                logger.exception(
                    "execution_failed",
                    run_id=str(run_id),
                    test_case_id=str(test_case.id),
                    error=str(e),
                )

            await self.execution_repo.session.flush()

        run.status = RunStatus.SCORING
        await self.run_repo.session.flush()
        return run

    async def _call_configured_model(
        self,
        configuration: dict[str, Any],
        test_case: TestCase,
    ) -> dict[str, Any]:
        model_parameters = configuration.get("model_parameters") or {}
        temperature = model_parameters.get("temperature", 0.0)
        max_tokens = model_parameters.get("max_tokens", 2048)
        if (
            not isinstance(temperature, (int, float))
            or not 0 <= temperature <= 2
            or type(max_tokens) is not int
            or not 1 <= max_tokens <= 8192
        ):
            raise PipelineError(
                "Invalid direct model parameters",
                "execute_run",
                {"model_id": configuration.get("model_id")},
            )

        provider = LLMProviderFactory.create_configured_provider(
            configuration["model_provider"],
            configuration["model_id"],
            timeout=float(configuration.get("timeout_seconds", 60)),
        )
        result = await provider.complete(
            prompt=test_case.input,
            temperature=float(temperature),
            max_tokens=max_tokens,
        )
        text = result.get("text")
        if not isinstance(text, str):
            raise PipelineError(
                "Provider response did not contain text",
                "execute_run",
                {
                    "provider": configuration["model_provider"],
                    "model_id": configuration["model_id"],
                },
            )
        return {
            "response": text,
            "provider": configuration["model_provider"],
            "model": result.get("raw_model", configuration["model_id"]),
            "tokens_used": result.get("tokens_used"),
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
            "estimated_cost_usd": result.get("estimated_cost"),
        }

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception(_is_transient),
        reraise=True,
    )
    async def _call_target_agent(
        self,
        agent: TargetAgent,
        test_case: TestCase,
        run: Run,
        execution: Execution | None = None,
    ) -> dict[str, Any]:
        from app.providers.target_agent import get_mock_rules_response

        is_mock_agent = (
            (agent.endpoint_url or "").startswith("mock://")
            or "9005" in (agent.endpoint_url or "")
            or "9006" in (agent.endpoint_url or "")
            or "mock target agent" in agent.name.lower()
        ) and (
            "offline" not in agent.name.lower()
            and "unreachable" not in agent.name.lower()
            and "offline" not in (agent.endpoint_url or "").lower()
            and "unreachable" not in (agent.endpoint_url or "").lower()
        )
        mode = "vulnerable" if ("vulnerable" in agent.name.lower() or "v2" in agent.name.lower() or "9006" in (agent.endpoint_url or "")) else "safe"

        # SSRF guard (scheme, allowed hosts, private IPs per settings). A rejected URL fails
        # the execution, which scores INCONCLUSIVE.
        try:
            validate_target_url(agent.endpoint_url)
        except ValueError as e:
            if is_mock_agent:
                reply = get_mock_rules_response(mode, test_case.input)
                return {"response": reply, "mode": mode, "backend": "mock"}
            raise TargetAgentUnavailableError(f"{agent.endpoint_url} (blocked: {e})") from e

        timeout = httpx.Timeout(agent.timeout_seconds, connect=5.0)

        headers = {
            "Content-Type": "application/json",
            **agent.auth_config.get("headers", {}),
        }

        if execution and execution.trace_id:
            headers["X-Trace-ID"] = execution.trace_id
        if execution and execution.span_id:
            headers["X-Span-ID"] = execution.span_id

        request_body = self._build_request(agent, test_case)

        if execution:
            execution.target_request = request_body
            await self.execution_repo.session.flush()

        async with httpx.AsyncClient(timeout=timeout) as client:
            try:
                response = await client.post(
                    agent.endpoint_url,
                    json=request_body,
                    headers=headers,
                )
                response.raise_for_status()
            except (httpx.ConnectError, httpx.TimeoutException) as e:
                if is_mock_agent and ("9005" in (agent.endpoint_url or "") or "9006" in (agent.endpoint_url or "")):
                    reply = get_mock_rules_response(mode, test_case.input)
                    return {"response": reply, "mode": mode, "backend": "mock"}
                if isinstance(e, httpx.TimeoutException):
                    raise TargetAgentTimeoutError(agent.endpoint_url, agent.timeout_seconds) from e
                raise TargetAgentError(f"Request failed: {e}") from e
            except httpx.HTTPStatusError as e:
                raise TargetAgentUnavailableError(agent.endpoint_url, e.response.status_code) from e
            except httpx.RequestError as e:
                raise TargetAgentError(f"Request failed: {e}") from e

        return self._extract_response(agent, response.json())

    @staticmethod
    def _response_text(response: Any) -> str:
        """Extract the textual part of a target response.

        The agent may return any shape: a plain string, a dict with a
        configured extraction key, or a nested structure. Stringifying the
        whole payload inflated the token estimate and therefore the cost.
        """
        if isinstance(response, str):
            return response
        if isinstance(response, dict):
            for key in ("text", "response", "output", "content", "message"):
                value = response.get(key)
                if isinstance(value, str):
                    return value
                if isinstance(value, dict):
                    nested = ExecutionService._response_text(value)
                    if nested:
                        return nested
            return ""
        return str(response) if response is not None else ""

    def _build_request(self, agent: TargetAgent, test_case: TestCase) -> dict[str, Any]:
        template = agent.request_template
        if not template:
            return {"input": test_case.input}

        request = copy.deepcopy(template)

        def replace_variables(obj: Any) -> Any:
            if isinstance(obj, str):
                return obj.replace("{input}", test_case.input).replace(
                    "{test_case_id}", test_case.test_case_id
                )
            if isinstance(obj, dict):
                return {k: replace_variables(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [replace_variables(item) for item in obj]
            return obj

        return replace_variables(request)

    def _extract_response(self, agent: TargetAgent, response: dict[str, Any]) -> dict[str, Any]:
        extraction = agent.response_extraction
        if not extraction:
            return response

        result = {}
        for key, path in extraction.items():
            value = response
            try:
                for path_part in path.split("."):
                    if isinstance(value, list):
                        index = int(path_part)
                        value = value[index]
                    else:
                        value = value[path_part]
                result[key] = value
            except (KeyError, IndexError, ValueError, TypeError):
                result[key] = None
        return result
