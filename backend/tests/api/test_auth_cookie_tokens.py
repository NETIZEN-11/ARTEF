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


def _request_without_cookie() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/auth/logout",
            "headers": [],
        }
    )


@pytest.mark.asyncio
async def test_refresh_rotates_http_only_cookie_without_returning_token_in_body():
    repo = AsyncMock()
    token_repo = AsyncMock()
    user_id = uuid4()
    token_id = uuid4().hex
    family_id = uuid4().hex
    repo.get.return_value = SimpleNamespace(
        is_active=True,
        username="test-user",
        email="test@example.com",
    )
    token_repo.get_by_token_id.return_value = SimpleNamespace(
        user_id=str(user_id),
        family_id=family_id,
        revoked_at=None,
    )
    token_repo.consume.return_value = True
    response = Response()
    db = AsyncMock()

    with (
        patch(
            "app.api.v1.auth.decode_refresh_token",
            return_value=SimpleNamespace(
                sub=str(user_id), jti=token_id, family_id=family_id
            ),
        ),
        patch("app.api.v1.auth.resolve_user_roles", return_value=["viewer"]),
        patch("app.api.v1.auth.get_scopes_for_roles", return_value=["viewer"]),
        patch("app.api.v1.auth.create_access_token", return_value="access-token"),
        patch(
            "app.api.v1.auth._issue_persisted_refresh_token",
            return_value=("rotated-refresh-token", "replacement-id", family_id),
        ),
        patch("app.api.v1.auth.RefreshTokenRepository", return_value=token_repo),
    ):
        result = await refresh_token(
            RefreshRequest(),
            _request_with_cookie("existing-refresh-token"),
            response,
            db,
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

    await logout(_request_without_cookie(), response)

    cookie = response.headers["set-cookie"]
    assert "artef_refresh_token=" in cookie
    assert "max-age=0" in cookie.lower()
    assert "httponly" in cookie.lower()
