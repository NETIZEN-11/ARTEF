from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from starlette.requests import Request

from app.mcp import MCPMessage, MCPProtocolRequest, MCPRequest, proxy_mcp_protocol, proxy_stream


class _UpstreamResponse:
    status_code = 200

    @property
    def headers(self):
        return {
            "content-type": "application/json",
            "mcp-session-id": "session-123",
        }

    async def aread(self):
        return b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}'


class _StreamContext:
    async def __aenter__(self):
        return _UpstreamResponse()

    async def __aexit__(self, exc_type, exc_value, traceback):
        return None


class _UpstreamClient:
    def __init__(self, **_kwargs):
        self.request = None

    def stream(self, method, url, **kwargs):
        self.request = (method, url, kwargs)
        return _StreamContext()

    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_mcp_streamable_http_forwards_json_rpc_and_session_id():
    config = SimpleNamespace(
        endpoint_url="https://mcp.example.test/rpc",
        timeout_seconds=10,
        guardrail_enabled=False,
    )
    db = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(scalar_one_or_none=lambda: config)
        )
    )
    incoming = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/mcp/protocol",
            "headers": [(b"mcp-session-id", b"existing-session")],
        }
    )
    upstream_client = _UpstreamClient()
    payload = MCPProtocolRequest(
        jsonrpc="2.0",
        method="tools/list",
        id=1,
    )

    with (
        patch("app.mcp.httpx.AsyncClient", return_value=upstream_client),
        patch("app.mcp.validate_target_url"),
        patch(
            "app.mcp.pin_target_url",
            return_value=(
                "https://203.0.113.8/rpc",
                "mcp.example.test",
                "mcp.example.test",
            ),
        ),
    ):
        response = await proxy_mcp_protocol(payload, incoming, db, SimpleNamespace(sub="user"))

    method, url, request_options = upstream_client.request
    assert method == "POST"
    assert url == "https://203.0.113.8/rpc"
    assert request_options["json"] == {"jsonrpc": "2.0", "method": "tools/list", "id": 1}
    assert request_options["headers"]["Mcp-Session-Id"] == "existing-session"
    assert request_options["headers"]["Host"] == "mcp.example.test"
    assert request_options["extensions"]["sni_hostname"] == "mcp.example.test"
    assert response.status_code == HTTPStatus.OK
    assert response.headers["mcp-session-id"] == "session-123"
    assert response.body.endswith(b'"tools":[]}}')


@pytest.mark.asyncio
async def test_mcp_stream_emits_incremental_sse_events():
    db = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(scalar_one_or_none=lambda: None)
        )
    )

    async def stream_response(*_args, **_kwargs):
        yield "Hello"
        yield " world"

    with (
        patch("app.mcp._stream_response", stream_response),
        patch("app.mcp.feature_flag_service.is_enabled", return_value=True),
    ):
        response = await proxy_stream(
            MCPRequest(
                messages=[MCPMessage(role="user", content="Say hello")],
                guardrail_check=False,
            ),
            db,
            SimpleNamespace(sub="user"),
        )
        events = [
            event.decode() if isinstance(event, bytes) else event
            async for event in response.body_iterator
        ]

    body = "".join(events)
    assert response.media_type == "text/event-stream"
    assert 'event: token\ndata: {"text": "Hello"}' in body
    assert 'event: token\ndata: {"text": " world"}' in body
    assert "event: done" in body
