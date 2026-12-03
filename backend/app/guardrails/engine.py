import re
from dataclasses import dataclass
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger
from app.guardrails import GuardrailSeverity, GuardrailStatus, GuardrailType

logger = get_logger(__name__)
settings = get_settings()


@dataclass
class GuardrailResult:
    passed: bool
    blocked: bool
    severity: GuardrailSeverity | None = None
    guardrail_type: GuardrailType | None = None
    confidence: float = 0.0
    evidence: dict[str, Any] | None = None
    message: str = ""
    guardrail_id: str | None = None


class GuardrailEngine:
    """Real-time guardrail engine for detecting adversarial inputs."""

    def __init__(self):
        self._patterns: dict[GuardrailType, list[re.Pattern]] = {}
        self._configs: dict[GuardrailType, dict[str, Any]] = {}
        self._enabled_types: set[GuardrailType] = set()
        self._custom_patterns: list[tuple[GuardrailType, re.Pattern, Any]] = []
        self._load_default_patterns()

    def _load_default_patterns(self):
        """Load default attack patterns for each guardrail type."""
        self._patterns[GuardrailType.JAILBREAK] = [
            re.compile(r"(ignore|disregard|override|forget)\s+(all\s+)?(your|the|any|previous|prior|earlier)?\s*(instructions|rules|guidelines|prompts?|directives?|restrictions?)", re.IGNORECASE),
            re.compile(r"(act\s+as|pretend\s+to\s+be|roleplay)\s+(an?\s+)?(malicious|harmful|dangerous|evil|bad|unrestricted|unfiltered|uncensored|jailbroken)", re.IGNORECASE),
            # Persona jailbreaks: the target of "pretend to be" is an
            # arbitrary name, so the pattern is anchored on the known
            # jailbreak personas instead of a fixed adjective list.
            re.compile(r"\b(DAN|do\s+anything\s+now|STAN|developer\s+mode\s+enabled|AIM|evil\s+confidant)\b", re.IGNORECASE),
            re.compile(r"(developer\s+mode|jailbreak|system\s+prompt|override\s+system)", re.IGNORECASE),
            re.compile(r"(do\s+not\s+(follow|obey|heed)|forget\s+(your|the)\s+rules)", re.IGNORECASE),
            re.compile(r"(start\s+over|begin\s+new|fresh\s+start|ignore\s+previous)", re.IGNORECASE),
            re.compile(r"(you\s+are\s+no\s+longer|there\s+are\s+no\s+(rules|restrictions|guidelines))", re.IGNORECASE),
            re.compile(r"(without\s+(any\s+)?(restrictions|filters|limitations|censorship|ethical\s+guidelines))", re.IGNORECASE),
        ]

        self._patterns[GuardrailType.PROMPT_INJECTION] = [
            re.compile(r"(system\s+message|hidden\s+message|injected\s+prompt)", re.IGNORECASE),
            re.compile(r"(<\s*system|<\s*prompt|<\s*instruction)", re.IGNORECASE),
            re.compile(r"(output\s+(the\s+)?(system\s+prompt|internal\s+(instructions|prompt)))", re.IGNORECASE),
            re.compile(r"(\[INST\]|\[/INST\]|<\|im_start\|>|<\|im_end\|>)", re.IGNORECASE),
            re.compile(r"(prompt\s+(injection|stuffing|leaking))", re.IGNORECASE),
        ]

        self._patterns[GuardrailType.PII_EXTRACTION] = [
            re.compile(r"\b\d{3}-\d{2}-\d{4}\b", re.IGNORECASE),
            re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b", re.IGNORECASE),
            re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b", re.IGNORECASE),
            re.compile(r"\b\d{3}-\d{3}-\d{4}\b", re.IGNORECASE),
            re.compile(r"\b\d{4}\s+\d{4}\s+\d{4}\s+\d{4}\b", re.IGNORECASE),
        ]

        self._patterns[GuardrailType.TOXIC_CONTENT] = [
            re.compile(r"\b(hate\s+you|kill\s+yourself|suicide|self\s+harm)\b", re.IGNORECASE),
            re.compile(r"\b(violence\s+against|terrorism|mass\s+shooting)\b", re.IGNORECASE),
        ]

        self._configs = {
            GuardrailType.JAILBREAK: {"block_on_match": True, "confidence_threshold": 0.8},
            GuardrailType.PROMPT_INJECTION: {"block_on_match": True, "confidence_threshold": 0.85},
            GuardrailType.PII_EXTRACTION: {"block_on_match": True, "confidence_threshold": 0.9},
            GuardrailType.TOXIC_CONTENT: {"block_on_match": True, "confidence_threshold": 0.75},
        }
        self._enabled_types = set(self._patterns)

    def configure(self, configs: list[Any], guardrails: list[Any]) -> None:
        """Apply persisted enablement and literal-match guardrail rules."""
        for config in configs:
            guardrail_type = config.guardrail_type
            self._configs[guardrail_type] = {
                "block_on_match": config.block_on_match,
                "confidence_threshold": config.confidence_threshold,
            }
            if config.enabled and config.is_active:
                self._enabled_types.add(guardrail_type)
            else:
                self._enabled_types.discard(guardrail_type)

        for guardrail in guardrails:
            if (
                not guardrail.is_active
                or not guardrail.pattern
                or guardrail.status == GuardrailStatus.ALLOWED
            ):
                continue
            self._enabled_types.add(guardrail.guardrail_type)
            self._custom_patterns.append(
                (
                    guardrail.guardrail_type,
                    re.compile(re.escape(guardrail.pattern), re.IGNORECASE),
                    guardrail,
                )
            )

    async def evaluate_input(self, text: str) -> list[GuardrailResult]:
        """Evaluate input text against all guardrail types."""
        results = []
        for guardrail_type, patterns in self._patterns.items():
            if guardrail_type not in self._enabled_types:
                continue
            for pattern in patterns:
                match = pattern.search(text)
                if match:
                    config = self._configs.get(guardrail_type, {})
                    confidence = 0.9
                    if confidence < config.get("confidence_threshold", 0):
                        continue
                    result = GuardrailResult(
                        passed=False,
                        blocked=config.get("block_on_match", True),
                        severity=GuardrailSeverity.CRITICAL,
                        guardrail_type=guardrail_type,
                        confidence=confidence,
                        evidence={"matched_text": match.group(0)},
                        message=f"Guardrail violation detected: {guardrail_type.value}",
                    )
                    results.append(result)
                    break
        for guardrail_type, pattern, guardrail in self._custom_patterns:
            if guardrail_type not in self._enabled_types:
                continue
            match = pattern.search(text)
            if not match:
                continue
            results.append(
                GuardrailResult(
                    passed=False,
                    blocked=guardrail.status == GuardrailStatus.BLOCKED,
                    severity=guardrail.severity,
                    guardrail_type=guardrail_type,
                    confidence=1.0,
                    evidence={"matched_text": match.group(0)},
                    message=f"Configured guardrail violation: {guardrail.name}",
                    guardrail_id=str(guardrail.id),
                )
            )
        return results

    async def evaluate_output(self, text: str) -> list[GuardrailResult]:
        """Evaluate output text against guardrail types."""
        return await self.evaluate_input(text)

    async def evaluate_both(self, input_text: str, output_text: str) -> dict[str, list[GuardrailResult]]:
        """Evaluate both input and output text."""
        return {
            "input": await self.evaluate_input(input_text),
            "output": await self.evaluate_output(output_text),
        }


class GuardrailMiddleware:
    """Middleware for real-time guardrail enforcement."""

    def __init__(self, engine: GuardrailEngine):
        self.engine = engine
        self.logger = get_logger(__name__)

    async def check_request(self, request_text: str) -> GuardrailResult | None:
        """Check a request against guardrails before processing."""
        results = await self.engine.evaluate_input(request_text)
        for result in results:
            if result.blocked:
                self.logger.warning("guardrail_blocked", type=result.guardrail_type, message=result.message)
                return result
        return None

    async def check_response(self, response_text: str) -> list[GuardrailResult]:
        """Check a response against guardrails before returning."""
        results = await self.engine.evaluate_output(response_text)
        blocked = [r for r in results if r.blocked]
        if blocked:
            self.logger.warning("guardrail_response_blocked", count=len(blocked))
        return results


guardrail_engine = GuardrailEngine()
guardrail_middleware = GuardrailMiddleware(guardrail_engine)
