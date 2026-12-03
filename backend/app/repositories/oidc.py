from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.oidc import OIDCIdentity, OIDCLoginState
from app.repositories.base import BaseRepository


class OIDCLoginStateRepository(BaseRepository[OIDCLoginState]):
    def __init__(self, session: AsyncSession):
        super().__init__(OIDCLoginState, session)

    async def consume(self, state_hash: str) -> OIDCLoginState | None:
        now = datetime.now(UTC)
        result = await self.session.execute(
            update(OIDCLoginState)
            .where(
                OIDCLoginState.state_hash == state_hash,
                OIDCLoginState.expires_at > now,
                OIDCLoginState.consumed_at.is_(None),
            )
            .values(consumed_at=now)
            .returning(
                OIDCLoginState.state_hash,
                OIDCLoginState.nonce,
                OIDCLoginState.code_verifier,
                OIDCLoginState.expires_at,
                OIDCLoginState.consumed_at,
            )
        )
        row = result.one_or_none()
        if row is None:
            return None
        return OIDCLoginState(
            state_hash=row.state_hash,
            nonce=row.nonce,
            code_verifier=row.code_verifier,
            expires_at=row.expires_at,
            consumed_at=row.consumed_at,
        )


class OIDCIdentityRepository(BaseRepository[OIDCIdentity]):
    def __init__(self, session: AsyncSession):
        super().__init__(OIDCIdentity, session)

    async def get_by_issuer_subject(self, issuer: str, subject: str) -> OIDCIdentity | None:
        result = await self.session.execute(
            select(OIDCIdentity).where(
                OIDCIdentity.issuer == issuer,
                OIDCIdentity.subject == subject,
            )
        )
        return result.scalar_one_or_none()

    async def get_by_issuer_user(self, issuer: str, user_id: str) -> OIDCIdentity | None:
        result = await self.session.execute(
            select(OIDCIdentity).where(
                OIDCIdentity.issuer == issuer,
                OIDCIdentity.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()
