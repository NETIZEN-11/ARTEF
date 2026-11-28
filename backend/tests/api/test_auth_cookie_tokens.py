from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from starlette.requests import Request
from starlette.responses import Response

from app.api.v1.auth import RefreshRequest, logout, refresh_token


def _request_with_cookie(refresh_token: str | None = None) -> Request:
    headers = [(b"x-refresh-token-cookie", b"true")]
    if refresh_token:
        headers.append((b"cookie", f"artef_refresh_token={refresh_token}".encode()))
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/auth/refresh",
            "headers": headers,
        }
    )


@pytest.mark.asyncio
async def test_refresh_rotates_http_only_cookie_without_returning_token_in_body():
    repo = AsyncMock()
    user_id = uuid4()
    repo.get.return_value = SimpleNamespace(
        is_active=True,
        username="test-user",
        email="test@example.com",
    )
    response = Response()

    with (
        patch(
            "app.api.v1.auth.decode_refresh_token",
            return_value=SimpleNamespace(sub=str(user_id)),
        ),
        patch("app.api.v1.auth.resolve_user_roles", return_value=["viewer"]),
        patch("app.api.v1.auth.get_scopes_for_roles", return_value=["viewer"]),
        patch("app.api.v1.auth.create_access_token", return_value="access-token"),
        patch("app.api.v1.auth.create_refresh_token", return_value="rotated-refresh-token"),
    ):
        result = await refresh_token(
            RefreshRequest(),
            _request_with_cookie("existing-refresh-token"),
            response,
            object(),
            repo,
        )

    assert result.access_token == "access-token"
    assert result.refresh_token is None
    cookie = response.headers["set-cookie"]
    assert "artef_refresh_token=rotated-refresh-token" in cookie
    assert "httponly" in cookie.lower()
    assert "path=/api/v1/auth" in cookie.lower()


@pytest.mark.asyncio
async def test_logout_clears_refresh_cookie():
    response = Response()

    await logout(response)

    cookie = response.headers["set-cookie"]
    assert "artef_refresh_token=" in cookie
    assert "max-age=0" in cookie.lower()
    assert "httponly" in cookie.lower()
