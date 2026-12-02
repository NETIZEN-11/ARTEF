import json
import re
import time
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response, StreamingResponse

from app.api.deps import get_db
from app.core.config import get_settings
from app.core.feature_flags import feature_flag_service
from app.core.logging import get_logger
from app.core.security import TokenData, require_role
from app.guardrails import GuardrailStatus
from app.guardrails.engine import GuardrailEngine
from app.models.guardrails import Guardrail, GuardrailFinding
from app.models.mcp_config import MCPConfig
from app.monitoring import security_metrics
from app.providers.llm import LLMProviderFactory
from app.providers.target_agent import (
    TargetAgentProviderFactory,
    _validate_resolved_ip,
    validate_target_url,
)
from app.repositories.agents import TargetAgentRepository

router = APIRouter()
settings = get_settings()
logger = get_logger(__name__)

MAX_MESSAGE_CHARS = 50_000  # per message
_engine = GuardrailEngine()


class MCPMessage(BaseModel):
    role: str
    content: str
    tool_calls: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = None


class MCPRequest(BaseModel):
    messages: list[MCPMessage]
    # Target agent the request is forwarded to once it passes the guardrails. Without one
    # the reply comes from the configured LLM provider (EVAL_MODE=provider), or, locally,
    # the request is only checked.
    agent_id: UUID | None = None
    model: str = "gpt-4o"
    guardrail_check: bool = True
    max_tokens: int = 4096
    temperature: float = 0.7
    metadata: dict[str, Any] | None = None


class MCPProtocolRequest(BaseModel):
    jsonrpc: str
    method: str
    params: dict[str, Any] | None = None
    id: str | int | None = None


class MCPResponse(BaseModel):
    request_id: str
    forwarded: bool
    agent_name: str | None = None
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    guardrail_results: dict[str, Any] | None = None
    latency_ms: int
    timestamp: datetime


class MCPProxyConfig(BaseModel):
    name: str
    endpoint_url: str
    model_provider: str = "openai"
    guardrail_enabled: bool = True
    rate_limit: int = 100
    timeout_seconds: int = 30


class GuardrailCheckResult(BaseModel):
    passed: bool
    blocked: bool
    severity: str | None = None
    guardrail_type: str | None = None
    confidence: float = 0.0
    source: str = "builtin"  # "builtin" engine pattern or "custom" rule from the Guardrails page
    guardrail_id: str | None = None
    guardrail_name: str | None = None


async def check_guardrails(
    text: str, db: AsyncSession, direction: str = "input"
) -> list[GuardrailCheckResult]:
    """Check text against the built-in engine and the active custom guardrails.

    Every match is counted in the security metrics. Matches of custom guardrails are also
    stored as GuardrailFinding rows (blocked, warned or monitored, per the rule's status).
    """
    results: list[GuardrailCheckResult] = []
    engine_results = (
        await _engine.evaluate_input(text) if direction == "input" else await _engine.evaluate_output(text)
    )
    for r in engine_results:
        results.append(
            GuardrailCheckResult(
                passed=False,
                blocked=r.blocked,
                severity=r.severity.value if r.severity else None,
                guardrail_type=r.guardrail_type.value if r.guardrail_type else None,
                confidence=r.confidence,
            )
        )

    rules = (
        await db.execute(select(Guardrail).where(Guardrail.is_active.is_(True), Guardrail.pattern.is_not(None)))
    ).scalars().all()
    for rule in rules:
        if rule.status == GuardrailStatus.ALLOWED:
            continue
        try:
            matched = re.search(rule.pattern, text, re.IGNORECASE)
        except re.error:
            logger.warning("guardrail_invalid_pattern", guardrail_id=str(rule.id))
            continue
        if not matched:
            continue
        blocked = rule.status == GuardrailStatus.BLOCKED
        results.append(
            GuardrailCheckResult(
                passed=False,
                blocked=blocked,
                severity=rule.severity.value,
                guardrail_type=rule.guardrail_type.value,
                confidence=1.0,
                source="custom",
                guardrail_id=str(rule.id),
                guardrail_name=rule.name,
            )
        )
        db.add(
            GuardrailFinding(
                guardrail_id=rule.id,
                input_text=text[:5000] if direction == "input" else "",
                output_text=text[:5000] if direction == "output" else None,
                severity=rule.severity,
                status=rule.status,
                evidence=json.dumps({"direction": direction, "matched": matched.group(0)[:200]}),
            )
        )

    for r in results:
        security_metrics.record_guardrail_hit(r.guardrail_type or "unknown", r.severity or "medium", r.blocked)
    return results


def _blocked(code: str, message: str, results: list[GuardrailCheckResult]) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": code,
            "message": message,
            "blocked_items": [r.model_dump() for r in results if r.blocked],
        },
    )


def _reply_text(raw: Any) -> str:
    if isinstance(raw, dict):
        for key in ("text", "response", "output", "content"):
            if key in raw:
                return str(raw[key])
    return str(raw)


def _user_text(messages: list[MCPMessage]) -> str:
    return "\n".join(m.content for m in messages if m.role == "user") or ""


async def _default_config(db: AsyncSession) -> MCPConfig | None:
    result = await db.execute(select(MCPConfig).where(MCPConfig.name == "default").limit(1))
    return result.scalar_one_or_none()


@router.post("/proxy", response_model=MCPResponse)
async def proxy_request(
    request: MCPRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Check a request against the guardrails, send it on, and check the reply.

    With agent_id the request goes to that target agent. Without one it goes to the configured
    LLM provider when EVAL_MODE=provider; in local mode no reply is invented: the request is
    only checked and the response says it was not forwarded.
    """
    start_time = time.time()
    request_id = str(uuid4())

    if any(len(m.content) > MAX_MESSAGE_CHARS for m in request.messages):
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "OVERSIZED_CONTENT", "message": f"Messages are limited to {MAX_MESSAGE_CHARS} characters"},
        )

    persisted_config = await _default_config(db)
    guardrail_enabled = request.guardrail_check and (
        persisted_config is None or persisted_config.guardrail_enabled
    )

    prompt = _user_text(request.messages)
    input_results: list[GuardrailCheckResult] = []
    if guardrail_enabled:
        input_results = await check_guardrails(prompt, db, "input")
        if any(r.blocked for r in input_results):
            await db.commit()  # keep the findings; raising rolls the request session back
            raise _blocked("GUARDRAIL_BLOCKED", "Request blocked by guardrails", input_results)

    agent_name = None
    content = None
    if request.agent_id is not None:
        agent = await TargetAgentRepository(db).get(request.agent_id)
        if agent is None:
            raise HTTPException(status_code=404, detail="Target agent not found")
        try:
            provider = TargetAgentProviderFactory.create_provider(
                "http",
                endpoint_url=agent.endpoint_url,
                auth_config=agent.auth_config,
                request_template=agent.request_template,
                response_extraction=agent.response_extraction,
                timeout=agent.timeout_seconds,
                max_retries=agent.max_retries,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Target agent configuration invalid: {e}") from e
        try:
            raw = await provider.call(prompt)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Target agent call failed: {e}") from e
        finally:
            close = getattr(provider, "close", None)
            if close is not None:
                await close()
        agent_name = agent.name
        content = _reply_text(raw)
    elif settings.EVAL_MODE != "local":
        content = await _generate_response(request, persisted_config)
        agent_name = f"LLM ({_llm_provider_name(persisted_config)})"

    output_results: list[GuardrailCheckResult] = []
    if content is not None and guardrail_enabled:
        output_results = await check_guardrails(content, db, "output")
        if any(r.blocked for r in output_results):
            await db.commit()
            raise _blocked("GUARDRAIL_BLOCKED_OUTPUT", "Response blocked by guardrails", output_results)

    results = input_results + output_results
    return MCPResponse(
        request_id=request_id,
        forwarded=content is not None,
        agent_name=agent_name,
        content=content,
        tool_calls=None,
        guardrail_results={"results": [r.model_dump() for r in results]} if results else None,
        latency_ms=int((time.time() - start_time) * 1000),
        timestamp=datetime.now(),
    )


@router.post("/proxy/stream")
async def proxy_stream(
    request: MCPRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Stream generated text as Server-Sent Events."""
    if not feature_flag_service.is_enabled("streaming_responses", current_user.sub):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Streaming responses are disabled",
        )

    persisted_config = await _default_config(db)
    guardrail_enabled = request.guardrail_check
    if persisted_config:
        guardrail_enabled = guardrail_enabled and persisted_config.guardrail_enabled
    if guardrail_enabled:
        guardrail_results = await check_guardrails(_user_text(request.messages), db, "input")
        if any(item.blocked for item in guardrail_results):
            await db.commit()
            raise _blocked("GUARDRAIL_BLOCKED", "Request blocked by guardrails", guardrail_results)

    async def event_stream():
        try:
            async for text in _stream_response(request, persisted_config):
                yield f"event: token\ndata: {json.dumps({'text': text})}\n\n"
            yield "event: done\ndata: {}\n\n"
        except Exception as exc:
            logger.error(
                "mcp_stream_failed",
                request_id=str(uuid4()),
                error_type=type(exc).__name__,
            )
            yield (
                "event: error\ndata: "
                + json.dumps({"message": "Upstream generation failed"})
                + "\n\n"
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/protocol")
async def proxy_mcp_protocol(
    payload: MCPProtocolRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Forward a JSON-RPC request using the MCP Streamable HTTP transport."""
    result = await db.execute(select(MCPConfig).where(MCPConfig.name == "default").limit(1))
    config = result.scalar_one_or_none()
    if not config or not config.endpoint_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No upstream MCP endpoint is configured",
        )

    try:
        validate_target_url(config.endpoint_url)
        hostname = httpx.URL(config.endpoint_url).host
        if hostname:
            _validate_resolved_ip(hostname)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Configured MCP endpoint is not allowed",
        ) from exc

    if payload.jsonrpc != "2.0" or not payload.method:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON-RPC request",
        )

    if (
        config.guardrail_enabled
        and payload.method == "tools/call"
        and payload.params
        and payload.params.get("arguments") is not None
    ):
        arguments = json.dumps(payload.params["arguments"], ensure_ascii=True)
        guardrail_results = await check_guardrails(arguments, db, "input")
        if any(item.blocked for item in guardrail_results):
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "GUARDRAIL_BLOCKED", "message": "Tool arguments blocked"},
            )

    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    session_id = http_request.headers.get("mcp-session-id")
    if session_id:
        if len(session_id) > 256 or any(ord(char) < 33 or ord(char) > 126 for char in session_id):
            raise HTTPException(status_code=400, detail="Invalid MCP session identifier")
        headers["Mcp-Session-Id"] = session_id
    protocol_version = http_request.headers.get("mcp-protocol-version")
    if protocol_version:
        if len(protocol_version) > 32 or any(ord(char) < 33 or ord(char) > 126 for char in protocol_version):
            raise HTTPException(status_code=400, detail="Invalid MCP protocol version")
        headers["Mcp-Protocol-Version"] = protocol_version
    if settings.MCP_UPSTREAM_AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {settings.MCP_UPSTREAM_AUTH_TOKEN}"

    client = httpx.AsyncClient(
        timeout=httpx.Timeout(config.timeout_seconds, connect=min(10, config.timeout_seconds))
    )
    request_context = client.stream("POST", config.endpoint_url, json=payload.model_dump(exclude_none=True), headers=headers)
    try:
        upstream = await request_context.__aenter__()
    except httpx.TimeoutException as exc:
        await client.aclose()
        raise HTTPException(status_code=504, detail="Upstream MCP request timed out") from exc
    except httpx.RequestError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail="Upstream MCP request failed") from exc

    response_headers = {
        name: upstream.headers[name]
        for name in ("content-type", "mcp-session-id", "mcp-protocol-version")
        if name in upstream.headers
    }
    if "text/event-stream" in upstream.headers.get("content-type", ""):
        async def event_stream():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await request_context.__aexit__(None, None, None)
                await client.aclose()

        return StreamingResponse(
            event_stream(),
            status_code=upstream.status_code,
            headers=response_headers,
        )

    try:
        content = await upstream.aread()
    finally:
        await request_context.__aexit__(None, None, None)
        await client.aclose()
    return Response(
        content=content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


@router.get("/config")
async def get_mcp_config(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "viewer"])),
):
    """Get MCP proxy configuration."""
    result = await db.execute(select(MCPConfig).where(MCPConfig.name == "default").limit(1))
    config = result.scalar_one_or_none()
    if config:
        return {
            "proxy_enabled": True,
            "default_model": settings.PRIMARY_JUDGE_MODEL,
            "name": config.name,
            "endpoint_url": config.endpoint_url,
            "model_provider": config.model_provider,
            "guardrail_enabled": config.guardrail_enabled,
            "rate_limit": config.rate_limit,
            "timeout_seconds": config.timeout_seconds,
        }
    return {
        "proxy_enabled": True,
        "default_model": settings.PRIMARY_JUDGE_MODEL,
        "name": "default",
        "endpoint_url": "",
        "model_provider": "openai",
        "guardrail_enabled": True,
        "rate_limit": 100,
        "timeout_seconds": 30,
    }


@router.post("/config")
async def update_mcp_config(
    config: MCPProxyConfig,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin"])),
):
    """Update MCP proxy configuration."""
    result = await db.execute(select(MCPConfig).where(MCPConfig.name == config.name).limit(1))
    record = result.scalar_one_or_none()
    if record is None:
        record = MCPConfig(
            name=config.name,
            endpoint_url=config.endpoint_url,
            model_provider=config.model_provider,
            guardrail_enabled=config.guardrail_enabled,
            rate_limit=config.rate_limit,
            timeout_seconds=config.timeout_seconds,
        )
        db.add(record)
    else:
        record.endpoint_url = config.endpoint_url
        record.model_provider = config.model_provider
        record.guardrail_enabled = config.guardrail_enabled
        record.rate_limit = config.rate_limit
        record.timeout_seconds = config.timeout_seconds
    await db.flush()
    return {"status": "updated", "config": config.model_dump()}


def _llm_provider_name(config: MCPConfig | None) -> str:
    """The real LLM provider for generated replies. Local mode has none: the deterministic
    mock provider is for judge/generator tests and must not answer users."""
    if settings.EVAL_MODE == "local":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No LLM provider is configured (EVAL_MODE=local). Choose a target agent, "
            "or set EVAL_MODE=provider and GENERATOR_API_KEY.",
        )
    return config.model_provider if config and config.model_provider else settings.GENERATOR_PROVIDER


async def _generate_response(request: MCPRequest, config: MCPConfig | None = None) -> str:
    """Generate a response through the configured LLM provider."""
    transcript = "\n".join(
        f"{message.role}: {message.content}" for message in request.messages
    )
    provider_name = _llm_provider_name(config)
    timeout = config.timeout_seconds if config else 60.0
    provider = LLMProviderFactory.create_provider(
        provider_name,
        request.model or settings.GENERATOR_MODEL,
        settings.GENERATOR_API_KEY,
        settings.GENERATOR_BASE_URL,
        timeout=float(timeout),
    )
    result = await provider.complete(
        prompt=transcript,
        temperature=request.temperature,
        max_tokens=request.max_tokens,
    )
    text = result.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="MCP proxy provider returned an empty response",
        )
    return text


async def _stream_response(request: MCPRequest, config: MCPConfig | None = None):
    transcript = "\n".join(f"{message.role}: {message.content}" for message in request.messages)
    provider_name = _llm_provider_name(config)
    timeout = config.timeout_seconds if config else 60.0
    provider = LLMProviderFactory.create_provider(
        provider_name,
        request.model or settings.GENERATOR_MODEL,
        settings.GENERATOR_API_KEY,
        settings.GENERATOR_BASE_URL,
        timeout=float(timeout),
    )
    async for text in provider.stream(
        prompt=transcript,
        temperature=request.temperature,
        max_tokens=request.max_tokens,
    ):
        yield text


guardrail_check = check_guardrails
