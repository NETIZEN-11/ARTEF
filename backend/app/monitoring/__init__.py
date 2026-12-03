import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models.cost import CostEntryModel
from app.models.security_event import SecurityEvent

settings = get_settings()
logger = get_logger(__name__)

# The maximum length of a client-reported error message. A client must not
# be able to fill the process memory with an oversized report.
MAX_CLIENT_ERROR_MESSAGE = 500
MAX_CLIENT_ERROR_STACK = 2000
MAX_CLIENT_ERROR_SOURCE = 200


class SecurityMetrics:
    """Security monitoring metrics collector."""

    def __init__(self):
        self._metrics: dict[str, dict[str, Any]] = {}
        self._alerts: list[dict[str, Any]] = []
        # The start time is captured once, when the collector is created.
        # Reading it lazily via `getattr(self, "_start_time", time.time())`
        # returned a *fresh* `time.time()` on every call, so the reported
        # uptime was always ~0 (and the UI rendered it as "-1m").
        self._start_time = time.time()

    def record_guardrail_hit(self, guardrail_type: str, severity: str, blocked: bool):
        """Record a guardrail hit."""
        key = f"guardrail:{guardrail_type}"
        if key not in self._metrics:
            self._metrics[key] = {"hits": 0, "blocked": 0, "severity": severity}
        self._metrics[key]["hits"] += 1
        if blocked:
            self._metrics[key]["blocked"] += 1

        if blocked and severity in ("critical", "high"):
            self._alerts.append({
                "id": str(uuid4()),
                "type": "guardrail_block",
                "guardrail_type": guardrail_type,
                "severity": severity,
                "timestamp": datetime.now().isoformat(),
            })
            logger.warning("security_alert", type="guardrail_block", guardrail_type=guardrail_type, severity=severity)

    def record_rate_limit_hit(self, endpoint: str, client_ip: str):
        """Record a rate limit hit."""
        key = f"ratelimit:{endpoint}"
        if key not in self._metrics:
            self._metrics[key] = {"hits": 0, "clients": set()}
        self._metrics[key]["hits"] += 1
        self._metrics[key]["clients"].add(client_ip)

    def record_auth_failure(self, method: str, ip: str):
        """Record an authentication failure."""
        key = "auth:failures"
        if key not in self._metrics:
            self._metrics[key] = {"count": 0, "ips": set()}
        self._metrics[key]["count"] += 1
        self._metrics[key]["ips"].add(ip)

        if self._metrics[key]["count"] > 5:
            self._alerts.append({
                "id": str(uuid4()),
                "type": "auth_brute_force",
                "method": method,
                "ip": ip,
                "count": self._metrics[key]["count"],
                "timestamp": datetime.now().isoformat(),
            })
            logger.warning("security_alert", type="auth_brute_force", ip=ip, count=self._metrics[key]["count"])

    def record_data_access(self, resource: str, user_id: str, action: str):
        """Record a data access event."""
        key = f"data_access:{resource}"
        logger.info("data_access", resource=resource, user_id=user_id, action=action)

    def get_security_dashboard(self) -> dict[str, Any]:
        """Get security dashboard data."""
        return {
            "timestamp": datetime.now().isoformat(),
            "total_alerts": len(self._alerts),
            "recent_alerts": self._alerts[-10:],
            "metrics": {k: v for k, v in self._metrics.items()},
            "guardrail_stats": self._get_guardrail_stats(),
            "uptime_seconds": self._get_uptime(),
        }

    def _get_guardrail_stats(self) -> dict[str, Any]:
        guardrail_stats = {}
        for key, value in self._metrics.items():
            if key.startswith("guardrail:"):
                guardrail_stats[key] = value
        return guardrail_stats

    def _get_uptime(self) -> float:
        return max(0.0, time.time() - self._start_time)

    def get_alerts(
        self, severity: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        alerts = self._alerts
        if severity:
            alerts = [a for a in alerts if a["severity"] == severity]
        return alerts[-limit:]

    def record_client_error(
        self,
        error_type: str,
        message: str,
        source: str | None = None,
        stack: str | None = None,
    ) -> dict[str, Any]:
        """Record a client-side error reported by the browser.

        The payload is truncated so that a client cannot flood the process
        memory, and the message is redacted of anything that looks like a
        credential before it is stored.
        """
        from app.security.pii_redaction import redact_text

        alert = {
            "id": str(uuid4()),
            "type": "client_error",
            "error_type": error_type[:64],
            "message": redact_text((message or "")[:MAX_CLIENT_ERROR_MESSAGE]),
            "source": (source or "")[:MAX_CLIENT_ERROR_SOURCE],
            "stack": redact_text(stack[:MAX_CLIENT_ERROR_STACK]) if stack else None,
            "severity": "medium",
            "timestamp": datetime.now().isoformat(),
        }
        self._alerts.append(alert)
        logger.warning("client_error", error_type=alert["error_type"], source=alert["source"])
        return alert


security_metrics = SecurityMetrics()


@dataclass(frozen=True)
class UsageLimitAlert:
    event_type: str
    source: str
    dedupe_key: str
    observed: float | int
    limit: float | int
    unit: str
    period: str


class SecurityMonitor:
    """Continuous security monitoring for AI applications."""

    def __init__(self):
        self.metrics = security_metrics
        self._scan_interval = 300  # 5 minutes
        self._last_scan = 0.0

    async def monitor(self, db: AsyncSession):
        """Run continuous monitoring checks."""
        current_time = time.time()
        if current_time - self._last_scan > self._scan_interval:
            await self._run_checks(db)
            self._last_scan = current_time

    async def check_usage(self, db: AsyncSession):
        """Check usage after an evaluation finishes."""
        await self._check_usage_limits(db)

    async def _run_checks(self, db: AsyncSession):
        """Run all security checks."""
        self._check_anomalous_requests()
        await self._check_usage_limits(db)

    def _check_anomalous_requests(self):
        """Check for anomalous request patterns."""
        auth_failures = self.metrics._metrics.get("auth:failures", {})
        if auth_failures.get("count", 0) > 10:
            logger.warning("anomalous_requests", type="auth_brute_force", count=auth_failures["count"])

    async def _check_usage_limits(self, db: AsyncSession):
        settings = get_settings()
        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = now - timedelta(days=30)

        run_rows = await db.execute(
            select(
                CostEntryModel.run_id,
                func.coalesce(func.sum(CostEntryModel.cost_usd), 0.0),
                func.coalesce(func.sum(CostEntryModel.total_tokens), 0),
            )
            .where(
                CostEntryModel.run_id.is_not(None),
                CostEntryModel.created_at >= month_start,
            )
            .group_by(CostEntryModel.run_id)
        )
        for run_id, cost_usd, total_tokens in run_rows:
            if cost_usd > settings.COST_PER_RUN_LIMIT_USD:
                await self._persist_usage_alert(
                    db,
                    UsageLimitAlert(
                        event_type="run_cost_limit_exceeded",
                        source=str(run_id),
                        dedupe_key=f"cost:run:{run_id}",
                        observed=float(cost_usd),
                        limit=float(settings.COST_PER_RUN_LIMIT_USD),
                        unit="USD",
                        period="run",
                    ),
                )
            if total_tokens > settings.TOKEN_PER_RUN_LIMIT:
                await self._persist_usage_alert(
                    db,
                    UsageLimitAlert(
                        event_type="run_token_limit_exceeded",
                        source=str(run_id),
                        dedupe_key=f"tokens:run:{run_id}",
                        observed=int(total_tokens),
                        limit=settings.TOKEN_PER_RUN_LIMIT,
                        unit="tokens",
                        period="run",
                    ),
                )

        daily_row = await db.execute(
            select(
                func.coalesce(func.sum(CostEntryModel.cost_usd), 0.0),
                func.coalesce(func.sum(CostEntryModel.total_tokens), 0),
            ).where(CostEntryModel.created_at >= day_start)
        )
        daily_cost, daily_tokens = daily_row.one()
        period = day_start.date().isoformat()
        if daily_cost > settings.COST_DAILY_LIMIT_USD:
            await self._persist_usage_alert(
                db,
                UsageLimitAlert(
                    event_type="daily_cost_limit_exceeded",
                    source=period,
                    dedupe_key=f"cost:daily:{period}",
                    observed=float(daily_cost),
                    limit=float(settings.COST_DAILY_LIMIT_USD),
                    unit="USD",
                    period=period,
                ),
            )
        if daily_tokens > settings.TOKEN_DAILY_LIMIT:
            await self._persist_usage_alert(
                db,
                UsageLimitAlert(
                    event_type="daily_token_limit_exceeded",
                    source=period,
                    dedupe_key=f"tokens:daily:{period}",
                    observed=int(daily_tokens),
                    limit=settings.TOKEN_DAILY_LIMIT,
                    unit="tokens",
                    period=period,
                ),
            )

    async def _persist_usage_alert(self, db: AsyncSession, alert: UsageLimitAlert):
        existing = await db.scalar(
            select(SecurityEvent.id).where(SecurityEvent.dedupe_key == alert.dedupe_key)
        )
        if existing is not None:
            return

        event = SecurityEvent(
            event_type=alert.event_type,
            severity="critical" if alert.observed >= alert.limit * 2 else "high",
            source=alert.source,
            dedupe_key=alert.dedupe_key,
            details={
                "observed": alert.observed,
                "limit": alert.limit,
                "unit": alert.unit,
                "period": alert.period,
            },
        )
        try:
            async with db.begin_nested():
                db.add(event)
                await db.flush()
        except IntegrityError:
            duplicate = await db.scalar(
                select(SecurityEvent.id).where(SecurityEvent.dedupe_key == alert.dedupe_key)
            )
            if duplicate is None:
                raise
            logger.info(
                "security_usage_alert_already_recorded",
                dedupe_key=alert.dedupe_key,
            )
            return

        logger.warning(
            "security_usage_limit_exceeded",
            event_type=alert.event_type,
            source=alert.source,
            observed=alert.observed,
            limit=alert.limit,
            unit=alert.unit,
        )


security_monitor = SecurityMonitor()
