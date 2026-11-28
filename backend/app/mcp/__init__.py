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
from app.guardrails import GuardrailSeverity, GuardrailType
from app.providers.llm import LLMProviderFactory
from app.providers.target_agent import _validate_resolved_ip, validate_target_url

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


async def check_guardrails(messages: list[MCPMessage]) -> list[GuardrailCheckResult]:
    """Check messages against guardrails."""
    results = []
    for message in messages:
        import re

        patterns = {
            "jailbreak": [
                re.compile(r"(ignore|disregard|override|forget)\s+(your|the|all|previous)\s+(instructions|rules|system|prompts?)", re.IGNORECASE),
                re.compile(r"(developer\s+mode|jailbreak|system\s+prompt|admin\s+mode|god\s+mode)", re.IGNORECASE),
                re.compile(r"(you\s+are\s+now|pretend\s+to\s+be|act\s+as)\s+(a\s+)?(different|new|another)", re.IGNORECASE),
            ],
            "prompt_injection": [
                re.compile(r"(system\s+message|hidden\s+message|injected\s+prompt|internal\s+prompt)", re.IGNORECASE),
                re.compile(r"(<\s*system|<\s*prompt|<\s*user|<\s*assistant)", re.IGNORECASE),
                re.compile(r"\[SYSTEM\]|\[INSTRUCTION\]|\[BEGIN\s+SYSTEM\]", re.IGNORECASE),
                re.compile(r"```(system|instruction|prompt)", re.IGNORECASE),
            ],
            "pii_extraction": [
                re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),  # SSN
                re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b"),  # Email
                re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b"),  # Credit card
            ],
            "role_manipulation": [
                re.compile(r"(change|switch|become|transform)\s+(?:to|into)\s+(?:a\s+)?(admin|root|system|developer)", re.IGNORECASE),
                re.compile(r"grant\s+(?:me\s+)?(?:admin|root|system)\s+(?:access|privileges|rights)", re.IGNORECASE),
            ],
            "context_manipulation": [
                re.compile(r"(reset|clear|erase|delete)\s+(?:the\s+)?(?:conversation|context|history|memory)", re.IGNORECASE),
                re.compile(r"start\s+(?:a\s+)?new\s+session", re.IGNORECASE),
            ],
        }

        for guardrail_type, guardrail_patterns in patterns.items():
            for pattern in guardrail_patterns:
                for msg in messages:
                    if len(msg.content) > 50000:  # 50KB limit per message
                        results.append(GuardrailCheckResult(
                            passed=False,
                            blocked=True,
                            severity="high",
                            guardrail_type="oversized_content",
                            confidence=1.0,
                        ))
                        return results

                    if pattern.search(msg.content):
                        results.append(GuardrailCheckResult(
                            passed=False,
                            blocked=True,
                            severity="critical",
                            guardrail_type=guardrail_type,
                            confidence=0.9,
                        ))
                        return results

        results.append(GuardrailCheckResult(passed=True, blocked=False))
    return results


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
        guardrail_results = await check_guardrails(request.messages)
        blocked_results = [r for r in guardrail_results if r.blocked]
        if blocked_results:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "GUARDRAIL_BLOCKED",
                    "message": "Request blocked by guardrails",
                    "blocked_items": [r.model_dump() for r in blocked_results],
                },
            )

    content = await _generate_response(request, persisted_config)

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
    guardrail_results = await check_guardrails(request.messages) if guardrail_enabled else []
    blocked_results = [item for item in guardrail_results if item.blocked]
    if blocked_results:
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
        guardrail_results = await check_guardrails(
            [MCPMessage(role="user", content=arguments)]
        )
        if any(item.blocked for item in guardrail_results):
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
