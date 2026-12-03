from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import get_async_session, init_db
from app.models.cost import CostEntryModel
from app.models.security_event import SecurityEvent
from app.monitoring import SecurityMonitor

EXPECTED_USAGE_ALERT_COUNT = 4


@pytest.mark.asyncio
async def test_usage_limit_alerts_are_persisted_and_deduplicated(monkeypatch):
    await init_db()
    settings = get_settings()
    monkeypatch.setattr(settings, "COST_PER_RUN_LIMIT_USD", 0.1)
    monkeypatch.setattr(settings, "COST_DAILY_LIMIT_USD", 0.1)
    monkeypatch.setattr(settings, "TOKEN_PER_RUN_LIMIT", 100)
    monkeypatch.setattr(settings, "TOKEN_DAILY_LIMIT", 100)
    run_id = str(uuid4())

    async with get_async_session() as session:
        session.add(
            CostEntryModel(
                id=str(uuid4()),
                run_id=run_id,
                category="llm_inference",
                provider="test",
                model="test-model",
                input_tokens=250,
                output_tokens=250,
                total_tokens=500,
                cost_usd=0.5,
                created_at=datetime.now(UTC),
            )
        )
        await session.flush()

        monitor = SecurityMonitor()
        await monitor.check_usage(session)
        await monitor.check_usage(session)

        result = await session.execute(
            select(SecurityEvent).where(
                SecurityEvent.dedupe_key.in_(
                    [
                        f"cost:run:{run_id}",
                        f"tokens:run:{run_id}",
                        f"cost:daily:{datetime.now(UTC).date().isoformat()}",
                        f"tokens:daily:{datetime.now(UTC).date().isoformat()}",
                    ]
                )
            )
        )
        events = result.scalars().all()

    assert {event.event_type for event in events} == {
        "run_cost_limit_exceeded",
        "run_token_limit_exceeded",
        "daily_cost_limit_exceeded",
        "daily_token_limit_exceeded",
    }
    assert len(events) == EXPECTED_USAGE_ALERT_COUNT
    assert all(event.severity == "critical" for event in events)
