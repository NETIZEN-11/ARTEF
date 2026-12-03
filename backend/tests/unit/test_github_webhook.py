import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException, status

from app.api.v1.integrations import (
    MAX_GITHUB_WEBHOOK_BYTES,
    receive_github_webhook,
)
from app.domain.enums import RunStatus

EXPECTED_PULL_REQUEST_NUMBER = 17
EXPECTED_FAILED_DISPATCH_COMMITS = 2


def _settings(secret: str, mappings=None):
    return SimpleNamespace(
        GITHUB_WEBHOOK_ENABLED=True,
        GITHUB_WEBHOOK_SECRET=secret,
        github_webhook_run_mappings=mappings or {},
    )


def _request_with_signature(secret: str, payload: bytes):
    signature = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()

    async def stream():
        yield payload

    return SimpleNamespace(
        stream=stream,
        headers={
            "x-hub-signature-256": f"sha256={signature}",
            "x-github-delivery": "delivery-123",
            "x-github-event": "pull_request",
        },
    )


@pytest.mark.asyncio
async def test_github_webhook_verifies_and_persists_signed_delivery():
    secret = "s" * 40
    body = json.dumps(
        {
            "action": "opened",
            "repository": {"full_name": "org/repository"},
            "pull_request": {"number": EXPECTED_PULL_REQUEST_NUMBER},
        }
    ).encode()
    db = MagicMock()
    db.execute = AsyncMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = None
    db.execute.return_value = query_result

    with patch(
        "app.api.v1.integrations.get_settings",
        return_value=_settings(secret),
    ):
        response = await receive_github_webhook(_request_with_signature(secret, body), db)

    assert response["accepted"] is True
    assert response["status"] == "unmapped"
    saved = db.add.call_args.args[0]
    assert saved.repository == "org/repository"
    assert saved.pull_request_number == EXPECTED_PULL_REQUEST_NUMBER
    assert saved.dispatch_status == "unmapped"
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_github_webhook_rejects_bad_signature_before_persisting():
    body = b'{"action":"opened"}'
    request = _request_with_signature("right-secret", body)
    request.headers["x-hub-signature-256"] = "sha256=" + "0" * 64
    db = AsyncMock()

    with patch(
        "app.api.v1.integrations.get_settings",
        return_value=_settings("right-secret"),
    ), pytest.raises(HTTPException) as error:
        await receive_github_webhook(request, db)

    assert error.value.status_code == status.HTTP_401_UNAUTHORIZED
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_github_webhook_deduplicates_an_accepted_delivery():
    secret = "s" * 40
    body = b'{"action":"opened"}'
    db = MagicMock()
    db.execute = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = SimpleNamespace(
        payload_sha256=hashlib.sha256(body).hexdigest(),
        dispatch_status="unmapped",
        evaluation_run_id=None,
    )
    db.execute.return_value = result

    with patch(
        "app.api.v1.integrations.get_settings",
        return_value=_settings(secret),
    ):
        response = await receive_github_webhook(_request_with_signature(secret, body), db)

    assert response["status"] == "duplicate"
    db.add.assert_not_called()
    db.flush.assert_not_called()


@pytest.mark.asyncio
async def test_github_webhook_rejects_delivery_id_with_changed_payload():
    secret = "s" * 40
    body = b'{"action":"opened"}'
    db = MagicMock()
    db.execute = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = SimpleNamespace(payload_sha256="0" * 64)
    db.execute.return_value = result

    with patch(
        "app.api.v1.integrations.get_settings",
        return_value=_settings(secret),
    ), pytest.raises(HTTPException) as error:
        await receive_github_webhook(_request_with_signature(secret, body), db)

    assert error.value.status_code == status.HTTP_409_CONFLICT
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_github_webhook_rejects_oversized_body_while_streaming():
    async def stream():
        yield b"x" * (MAX_GITHUB_WEBHOOK_BYTES + 1)

    request = SimpleNamespace(stream=stream, headers={})

    with patch(
        "app.api.v1.integrations.get_settings",
        return_value=_settings("secret"),
    ), pytest.raises(HTTPException) as error:
        await receive_github_webhook(request, MagicMock())

    assert error.value.status_code == status.HTTP_413_REQUEST_ENTITY_TOO_LARGE


@pytest.mark.asyncio
async def test_mapped_pull_request_creates_and_queues_evaluation():
    secret = "s" * 40
    suite_id = uuid4()
    agent_id = uuid4()
    repository = "org/repository"
    body = json.dumps(
        {
            "action": "opened",
            "repository": {"full_name": repository},
            "pull_request": {
                "number": EXPECTED_PULL_REQUEST_NUMBER,
                "head": {"sha": "a" * 40},
            },
        }
    ).encode()
    mapping = SimpleNamespace(suite_id=suite_id, target_agent_id=agent_id)
    configured = _settings(secret, {repository: mapping})
    suite = SimpleNamespace(id=str(suite_id), version=3)
    agent = SimpleNamespace(id=str(agent_id))
    query_results = []
    for row in (None, suite, agent, None):
        result = MagicMock()
        result.scalar_one_or_none.return_value = row
        query_results.append(result)
    db = MagicMock()
    db.execute = AsyncMock(side_effect=query_results)
    db.flush = AsyncMock()
    db.commit = AsyncMock()

    with (
        patch("app.api.v1.integrations.get_settings", return_value=configured),
        patch("app.api.v1.integrations.run_evaluation.apply_async") as dispatch,
    ):
        response = await receive_github_webhook(_request_with_signature(secret, body), db)

    delivery = db.add.call_args_list[0].args[0]
    run = db.add.call_args_list[1].args[0]
    assert response["status"] == "queued"
    assert delivery.dispatch_status == "queued"
    assert delivery.evaluation_run_id == run.id
    assert run.status is RunStatus.QUEUED
    assert run.config_snapshot["repository"] == repository
    assert run.config_snapshot["head_sha"] == "a" * 40
    dispatch.assert_called_once_with(args=[str(run.id)], retry=False)
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_dispatch_is_persisted_for_github_redelivery():
    secret = "s" * 40
    suite_id = uuid4()
    agent_id = uuid4()
    repository = "org/repository"
    body = json.dumps(
        {
            "action": "opened",
            "repository": {"full_name": repository},
            "pull_request": {
                "number": EXPECTED_PULL_REQUEST_NUMBER,
                "head": {"sha": "b" * 40},
            },
        }
    ).encode()
    mapping = SimpleNamespace(suite_id=suite_id, target_agent_id=agent_id)
    configured = _settings(secret, {repository: mapping})
    suite = SimpleNamespace(id=str(suite_id), version=3)
    agent = SimpleNamespace(id=str(agent_id))
    query_results = []
    for row in (None, suite, agent, None):
        result = MagicMock()
        result.scalar_one_or_none.return_value = row
        query_results.append(result)
    db = MagicMock()
    db.execute = AsyncMock(side_effect=query_results)
    db.flush = AsyncMock()
    db.commit = AsyncMock()

    with (
        patch("app.api.v1.integrations.get_settings", return_value=configured),
        patch(
            "app.api.v1.integrations.run_evaluation.apply_async",
            side_effect=RuntimeError("broker unavailable"),
        ),
        pytest.raises(HTTPException) as error,
    ):
        await receive_github_webhook(_request_with_signature(secret, body), db)

    delivery = db.add.call_args_list[0].args[0]
    run = db.add.call_args_list[1].args[0]
    assert error.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert delivery.dispatch_status == "dispatch_failed"
    assert delivery.evaluation_run_id == run.id
    assert run.status is RunStatus.FAILED
    assert run.error_message == "Could not queue GitHub-triggered evaluation"
    assert db.commit.await_count == EXPECTED_FAILED_DISPATCH_COMMITS

    retry_results = []
    for row in (delivery, suite, agent, None):
        result = MagicMock()
        result.scalar_one_or_none.return_value = row
        retry_results.append(result)
    retry_db = MagicMock()
    retry_db.execute = AsyncMock(side_effect=retry_results)
    retry_db.flush = AsyncMock()
    retry_db.commit = AsyncMock()

    with (
        patch("app.api.v1.integrations.get_settings", return_value=configured),
        patch("app.api.v1.integrations.run_evaluation.apply_async") as retry_dispatch,
    ):
        response = await receive_github_webhook(
            _request_with_signature(secret, body), retry_db
        )

    retried_run = retry_db.add.call_args.args[0]
    assert response["status"] == "queued"
    assert delivery.dispatch_status == "queued"
    assert delivery.evaluation_run_id == retried_run.id
    retry_dispatch.assert_called_once_with(args=[str(retried_run.id)], retry=False)
