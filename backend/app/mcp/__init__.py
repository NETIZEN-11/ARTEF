import json
import time
from datetime import datetime
from typing import Any
from uuid import uuid4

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
from app.models.mcp_config import MCPConfig
from app.guardrails import (
    Guardrail,
    GuardrailConfig,
    GuardrailFinding,
    GuardrailSeverity,
    GuardrailStatus,
)
from app.guardrails.engine import GuardrailEngine
from app.providers.llm import LLMProviderFactory
from app.providers.target_agent import pin_target_url, validate_target_url
from app.models.security_event import SecurityEvent

router = APIRouter()
settings = get_settings()
logger = get_logger(__name__)


class MCPMessage(BaseModel):
    role: str
    content: str
    tool_calls: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = None


class MCPRequest(BaseModel):
    messages: list[MCPMessage]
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
    content: str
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
    evidence: dict[str, Any] | None = None
    guardrail_id: str | None = None


async def check_guardrails(
    messages: list[MCPMessage],
    db: AsyncSession | None = None,
) -> list[GuardrailCheckResult]:
    """Evaluate messages using default and persisted guardrail rules."""
    engine = GuardrailEngine()
    if db is not None:
        configs = (
            await db.execute(
                select(GuardrailConfig).where(GuardrailConfig.is_active.is_(True))
            )
        ).scalars().all()
        guardrails = (
            await db.execute(select(Guardrail).where(Guardrail.is_active.is_(True)))
        ).scalars().all()
        engine.configure(configs, guardrails)

    results = []
    for message in messages:
        if len(message.content) > 50000:
            results.append(
                GuardrailCheckResult(
                    passed=False,
                    blocked=True,
                    severity="high",
                    guardrail_type="oversized_content",
                    confidence=1.0,
                )
            )
            continue
        violations = await engine.evaluate_input(message.content)
        if not violations:
            results.append(GuardrailCheckResult(passed=True, blocked=False))
            continue
        results.extend(
            GuardrailCheckResult(
                passed=item.passed,
                blocked=item.blocked,
                severity=item.severity.value if item.severity else None,
                guardrail_type=item.guardrail_type.value if item.guardrail_type else None,
                confidence=item.confidence,
                evidence=item.evidence,
                guardrail_id=item.guardrail_id,
            )
            for item in violations
        )
    return results


async def _persist_guardrail_findings(
    db: AsyncSession,
    results: list[GuardrailCheckResult],
    input_text: str,
    output_text: str | None = None,
) -> None:
    from app.security.pii_redaction import redact_text

    for result in results:
        if result.passed:
            continue
        severity = GuardrailSeverity(result.severity or "medium")
        status_value = GuardrailStatus.BLOCKED if result.blocked else GuardrailStatus.WARNED
        db.add(
            GuardrailFinding(
                guardrail_id=result.guardrail_id,
                input_text=redact_text(input_text[:50000]),
                output_text=redact_text(output_text[:50000]) if output_text else None,
                severity=severity,
                status=status_value,
                evidence=json.dumps(result.evidence or {}, sort_keys=True),
            )
        )
        db.add(
            SecurityEvent(
                event_type="guardrail_hit",
                severity=severity.value,
                source="mcp",
                details={
                    "guardrail_type": result.guardrail_type,
                    "blocked": result.blocked,
                    "guardrail_id": result.guardrail_id,
                },
            )
        )
    await db.flush()


def _messages_text(messages: list[MCPMessage]) -> str:
    return "\n".join(message.content for message in messages)


@router.post("/proxy", response_model=MCPResponse)
async def proxy_request(
    request: MCPRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Proxy request through MCP with guardrail checking."""
    start_time = time.time()
    request_id = str(uuid4())

    result = await db.execute(select(MCPConfig).where(MCPConfig.name == "default").limit(1))
    persisted_config = result.scalar_one_or_none()

    guardrail_results = []
    guardrail_enabled = request.guardrail_check
    if persisted_config:
        guardrail_enabled = guardrail_enabled and persisted_config.guardrail_enabled
    if guardrail_enabled:
        guardrail_results = await check_guardrails(request.messages, db)
        await _persist_guardrail_findings(
            db, guardrail_results, _messages_text(request.messages)
        )
        blocked_results = [r for r in guardrail_results if r.blocked]
        if blocked_results:
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "GUARDRAIL_BLOCKED",
                    "message": "Request blocked by guardrails",
                    "blocked_items": [r.model_dump() for r in blocked_results],
                },
            )

    content = await _generate_response(request, persisted_config)
    if guardrail_enabled:
        output_results = await check_guardrails(
            [MCPMessage(role="assistant", content=content)], db
        )
        await _persist_guardrail_findings(
            db,
            output_results,
            _messages_text(request.messages),
            output_text=content,
        )
        guardrail_results.extend(output_results)
        if any(result.blocked for result in output_results):
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "GUARDRAIL_BLOCKED",
                    "message": "Response blocked by guardrails",
                    "blocked_items": [
                        result.model_dump()
                        for result in output_results
                        if result.blocked
                    ],
                },
            )

    latency_ms = int((time.time() - start_time) * 1000)

    return MCPResponse(
        request_id=request_id,
        content=content,
        tool_calls=None,
        guardrail_results={"results": [r.model_dump() for r in guardrail_results]} if guardrail_results else None,
        latency_ms=latency_ms,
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

    result = await db.execute(select(MCPConfig).where(MCPConfig.name == "default").limit(1))
    persisted_config = result.scalar_one_or_none()
    guardrail_enabled = request.guardrail_check
    if persisted_config:
        guardrail_enabled = guardrail_enabled and persisted_config.guardrail_enabled
    guardrail_results = (
        await check_guardrails(request.messages, db) if guardrail_enabled else []
    )
    if guardrail_enabled:
        await _persist_guardrail_findings(
            db, guardrail_results, _messages_text(request.messages)
        )
    blocked_results = [item for item in guardrail_results if item.blocked]
    if blocked_results:
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "GUARDRAIL_BLOCKED",
                "message": "Request blocked by guardrails",
                "blocked_items": [item.model_dump() for item in blocked_results],
            },
        )

    async def event_stream():
        try:
            tokens = [text async for text in _stream_response(request, persisted_config)]
            response_text = "".join(tokens)
            if guardrail_enabled:
                output_results = await check_guardrails(
                    [MCPMessage(role="assistant", content=response_text)], db
                )
                await _persist_guardrail_findings(
                    db,
                    output_results,
                    _messages_text(request.messages),
                    output_text=response_text,
                )
                if any(result.blocked for result in output_results):
                    await db.commit()
                    yield (
                        "event: error\ndata: "
                        + json.dumps(
                            {
                                "code": "GUARDRAIL_BLOCKED",
                                "message": "Response blocked by guardrails",
                            }
                        )
                        + "\n\n"
                    )
                    return
            for text in tokens:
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
        pinned_url, authority, sni_hostname = pin_target_url(config.endpoint_url)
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
        guardrail_results = await check_guardrails(
            [MCPMessage(role="user", content=arguments)], db
        )
        await _persist_guardrail_findings(
            db, guardrail_results, arguments
        )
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
        timeout=httpx.Timeout(config.timeout_seconds, connect=min(10, config.timeout_seconds)),
        follow_redirects=False,
        trust_env=False,
    )
    headers["Host"] = authority
    request_context = client.stream(
        "POST",
        pinned_url,
        json=payload.model_dump(exclude_none=True),
        headers=headers,
        extensions={"sni_hostname": sni_hostname} if sni_hostname else {},
    )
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


async def _generate_response(request: MCPRequest, config: MCPConfig | None = None) -> str:
    """Generate a response through the configured LLM provider."""
    transcript = "\n".join(
        f"{message.role}: {message.content}" for message in request.messages
    )
    provider_name = (
        "mock"
        if settings.EVAL_MODE == "local"
        else (
            config.model_provider
            if config and config.model_provider
            else settings.GENERATOR_PROVIDER
        )
    )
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
    provider_name = (
        "mock"
        if settings.EVAL_MODE == "local"
        else (
            config.model_provider
            if config and config.model_provider
            else settings.GENERATOR_PROVIDER
        )
    )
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
