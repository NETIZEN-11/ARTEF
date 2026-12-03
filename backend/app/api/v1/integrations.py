import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.config import get_settings
from app.core.logging import get_logger
from app.domain.enums import AgentStatus, RunStatus
from app.models.baseline import Baseline
from app.models.integration import GitHubWebhookDelivery
from app.models.run import Run
from app.models.target_agent import TargetAgent
from app.models.test_suite import TestSuite
from app.workers.evaluation_tasks import run_evaluation

router = APIRouter()
logger = get_logger(__name__)
MAX_GITHUB_WEBHOOK_BYTES = 2 * 1024 * 1024
GITHUB_SIGNATURE_PREFIX = "sha256="
GITHUB_SIGNATURE_LENGTH = len(GITHUB_SIGNATURE_PREFIX) + hashlib.sha256().digest_size * 2
MAX_DELIVERY_ID_LENGTH = 128
MAX_EVENT_TYPE_LENGTH = 64
GITHUB_PR_EVALUATION_ACTIONS = {"opened", "reopened", "synchronize"}
GITHUB_COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-fA-F]{7,64}$")


def _verify_github_signature(body: bytes, signature: str | None, secret: str) -> bool:
    if (
        not signature
        or not signature.startswith(GITHUB_SIGNATURE_PREFIX)
        or len(signature) != GITHUB_SIGNATURE_LENGTH
    ):
        return False
    expected = GITHUB_SIGNATURE_PREFIX + hmac.new(
        secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, expected)


def _parse_webhook_payload(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=400, detail="Invalid JSON webhook payload") from error
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook payload must be a JSON object")
    return payload


async def _dispatch_pull_request_evaluation(
    db: AsyncSession,
    delivery: GitHubWebhookDelivery,
    payload: dict[str, Any],
) -> dict[str, Any]:
    settings = get_settings()
    delivery_id = delivery.delivery_id
    repository_data = payload.get("repository")
    repository = (
        repository_data.get("full_name")
        if isinstance(repository_data, dict)
        and isinstance(repository_data.get("full_name"), str)
        else None
    )
    pull_request = payload.get("pull_request")
    pull_request_number = (
        pull_request.get("number")
        if isinstance(pull_request, dict) and type(pull_request.get("number")) is int
        else None
    )
    if (
        delivery.event_type != "pull_request"
        or delivery.action not in GITHUB_PR_EVALUATION_ACTIONS
        or not repository
        or not pull_request_number
        or not isinstance(pull_request, dict)
    ):
        delivery.dispatch_status = "ignored"
        await db.commit()
        return {"accepted": True, "delivery_id": delivery_id, "status": "ignored"}

    mapping = settings.github_webhook_run_mappings.get(repository.casefold())
    if mapping is None:
        delivery.dispatch_status = "unmapped"
        await db.commit()
        return {"accepted": True, "delivery_id": delivery_id, "status": "unmapped"}

    head = pull_request.get("head")
    head_sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(head_sha, str) or not GITHUB_COMMIT_SHA_PATTERN.fullmatch(head_sha):
        delivery.dispatch_status = "configuration_error"
        await db.commit()
        raise HTTPException(status_code=400, detail="Pull-request payload has an invalid head SHA")

    suite_result = await db.execute(
        select(TestSuite).where(
            TestSuite.id == str(mapping.suite_id),
            TestSuite.is_active.is_(True),
        )
    )
    suite = suite_result.scalar_one_or_none()
    agent_result = await db.execute(
        select(TargetAgent).where(
            TargetAgent.id == str(mapping.target_agent_id),
            TargetAgent.allowed.is_(True),
            TargetAgent.status == AgentStatus.ACTIVE,
        )
    )
    agent = agent_result.scalar_one_or_none()
    if suite is None or agent is None:
        delivery.dispatch_status = "configuration_error"
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Configured GitHub evaluation suite or target agent is unavailable",
        )

    baseline_result = await db.execute(
        select(Baseline)
        .where(Baseline.suite_id == suite.id, Baseline.is_active.is_(True))
        .order_by(Baseline.created_at.desc())
        .limit(1)
    )
    baseline = baseline_result.scalar_one_or_none()
    run = Run(
        id=str(uuid4()),
        target_agent_id=agent.id,
        suite_id=suite.id,
        suite_version=suite.version,
        baseline_id=baseline.id if baseline else None,
        framework_version="1.0.0",
        model_versions={},
        prompt_versions={},
        config_snapshot={
            "source": "github_webhook",
            "repository": repository,
            "pull_request_number": pull_request_number,
            "head_sha": head_sha,
            "delivery_id": delivery_id,
            "configuration": {},
        },
        status=RunStatus.QUEUED,
    )
    db.add(run)
    await db.flush()
    delivery.evaluation_run_id = run.id
    delivery.dispatch_status = "queued"
    await db.commit()

    try:
        run_evaluation.apply_async(args=[str(run.id)], retry=False)
    except Exception as error:
        logger.exception(
            "github_evaluation_dispatch_failed",
            delivery_id=delivery_id,
            run_id=str(run.id),
            error=str(error),
        )
        run.status = RunStatus.FAILED
        run.error_message = "Could not queue GitHub-triggered evaluation"
        run.completed_at = datetime.now(UTC)
        delivery.dispatch_status = "dispatch_failed"
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not queue the pull-request evaluation",
        ) from error

    return {
        "accepted": True,
        "delivery_id": delivery_id,
        "evaluation_run_id": str(run.id),
        "status": "queued",
    }


@router.post("/github/webhook", status_code=status.HTTP_202_ACCEPTED)
async def receive_github_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    settings = get_settings()
    if not settings.GITHUB_WEBHOOK_ENABLED or not settings.GITHUB_WEBHOOK_SECRET:
        raise HTTPException(status_code=404, detail="GitHub webhook integration is disabled")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_GITHUB_WEBHOOK_BYTES:
            raise HTTPException(status_code=413, detail="GitHub webhook payload is too large")
        body.extend(chunk)
    body = bytes(body)
    signature = request.headers.get("x-hub-signature-256")
    if not _verify_github_signature(body, signature, settings.GITHUB_WEBHOOK_SECRET):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature")

    delivery_id = request.headers.get("x-github-delivery", "")
    event_type = request.headers.get("x-github-event", "")
    if (
        not delivery_id
        or len(delivery_id) > MAX_DELIVERY_ID_LENGTH
        or not event_type
        or len(event_type) > MAX_EVENT_TYPE_LENGTH
    ):
        raise HTTPException(status_code=400, detail="Missing or invalid GitHub delivery headers")
    payload = _parse_webhook_payload(body)

    payload_hash = hashlib.sha256(body).hexdigest()
    result = await db.execute(
        select(GitHubWebhookDelivery).where(
            GitHubWebhookDelivery.delivery_id == delivery_id
        )
    )
    existing = result.scalar_one_or_none()
    if existing:
        if existing.payload_sha256 != payload_hash:
            raise HTTPException(
                status_code=409,
                detail="Delivery ID was reused with a different payload",
            )
        if existing.dispatch_status not in {"dispatch_failed", "configuration_error"}:
            return {
                "accepted": True,
                "delivery_id": delivery_id,
                "evaluation_run_id": existing.evaluation_run_id,
                "status": "duplicate",
            }

    repository_data = payload.get("repository")
    repository = (
        repository_data.get("full_name")
        if isinstance(repository_data, dict)
        and isinstance(repository_data.get("full_name"), str)
        else None
    )
    pull_request = payload.get("pull_request")
    pull_request_number = (
        pull_request.get("number")
        if isinstance(pull_request, dict) and type(pull_request.get("number")) is int
        else None
    )
    if existing is None:
        delivery = GitHubWebhookDelivery(
            delivery_id=delivery_id,
            event_type=event_type,
            action=payload.get("action") if isinstance(payload.get("action"), str) else None,
            repository=repository,
            pull_request_number=pull_request_number,
            payload_sha256=payload_hash,
        )
        db.add(delivery)
    else:
        delivery = existing

    return await _dispatch_pull_request_evaluation(db, delivery, payload)
