from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.user import Permission, RefreshTokenRecord, Role, User
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    def __init__(self, session: AsyncSession):
        super().__init__(User, session)

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    async def get_by_username(self, username: str) -> User | None:
        result = await self.session.execute(select(User).where(User.username == username))
        return result.scalar_one_or_none()

    async def get_with_roles(self, id: UUID | str) -> User | None:
        result = await self.session.execute(
            select(User)
            .options(selectinload(User.roles).selectinload(Role.permissions))
            .where(or_(User.id == str(id), User.id == id))
        )
        return result.scalar_one_or_none()

    async def get_by_email_or_username(self, identifier: str) -> User | None:
        result = await self.session.execute(
            select(User).where(or_(User.email == identifier, User.username == identifier))
        )
        return result.scalar_one_or_none()

    async def list_active(self, skip: int = 0, limit: int = 100) -> list[User]:
        return await self.list(skip=skip, limit=limit, filters={"is_active": True})


class RoleRepository(BaseRepository[Role]):
    def __init__(self, session: AsyncSession):
        super().__init__(Role, session)

    async def get_by_name(self, name: str) -> Role | None:
        result = await self.session.execute(select(Role).where(Role.name == name))
        return result.scalar_one_or_none()

    async def get_with_permissions(self, id: UUID) -> Role | None:
        result = await self.session.execute(
            select(Role).options(selectinload(Role.permissions)).where(Role.id == id)
        )
        return result.scalar_one_or_none()


class PermissionRepository(BaseRepository[Permission]):
    def __init__(self, session: AsyncSession):
        super().__init__(Permission, session)

    async def get_by_name(self, name: str) -> Permission | None:
        result = await self.session.execute(select(Permission).where(Permission.name == name))
        return result.scalar_one_or_none()

    async def get_by_resource_action(self, resource: str, action: str) -> Permission | None:
        result = await self.session.execute(
            select(Permission).where(Permission.resource == resource, Permission.action == action)
        )
        return result.scalar_one_or_none()


class RefreshTokenRepository(BaseRepository[RefreshTokenRecord]):
    def __init__(self, session: AsyncSession):
        super().__init__(RefreshTokenRecord, session)

    async def get_by_token_id(self, token_id: str) -> RefreshTokenRecord | None:
        result = await self.session.execute(
            select(RefreshTokenRecord).where(RefreshTokenRecord.token_id == token_id)
        )
        return result.scalar_one_or_none()

    async def consume(self, token_id: str, replacement_id: str) -> bool:
        result = await self.session.execute(
            update(RefreshTokenRecord)
            .where(
                RefreshTokenRecord.token_id == token_id,
                RefreshTokenRecord.revoked_at.is_(None),
                RefreshTokenRecord.expires_at > datetime.now(UTC),
            )
            .values(
                revoked_at=datetime.now(UTC),
                replaced_by_token_id=replacement_id,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    async def revoke_family(self, family_id: str) -> int:
        result = await self.session.execute(
            update(RefreshTokenRecord)
            .where(
                RefreshTokenRecord.family_id == family_id,
                RefreshTokenRecord.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
            .execution_options(synchronize_session=False)
        )
        return result.rowcount or 0
