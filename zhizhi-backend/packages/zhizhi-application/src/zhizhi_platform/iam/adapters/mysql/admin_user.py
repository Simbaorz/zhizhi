"""SQLAlchemy administrator identity repository."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from gewu_core.errors import ApplicationError, ApplicationErrorKind
from gewu_core.time import utc_now
from zhizhi_platform.iam.adapters.mysql.models import AdminUserModel
from zhizhi_platform.iam.codes import canonical_stable_code
from zhizhi_platform.iam.models import AdminUser

SessionFactory = Callable[[], AsyncSession]


def admin_user_to_domain(row: AdminUserModel) -> AdminUser:
    return AdminUser(
        id=row.id,
        username=row.username,
        normalized_username=row.normalized_username,
        password_hash=row.password_hash,
        display_name=row.display_name,
        phone=row.phone,
        email=row.email,
        status=row.status,
        is_super=row.is_super,
        token_version=row.token_version,
        last_login_time=row.last_login_time,
        created_tenant_id=row.created_tenant_id,
        created_source=row.created_source,
        created_by_admin_user_id=row.created_by_admin_user_id,
        updated_by_admin_user_id=row.updated_by_admin_user_id,
        created_at=row.create_time,
        updated_at=row.update_time,
    )


_UNSET: object = object()


class MysqlAdminUserRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._sessions = session_factory

    async def get_by_id(self, user_id: str) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.get(AdminUserModel, user_id)
            return admin_user_to_domain(row) if row else None

    async def get_by_username(self, username: str) -> AdminUser | None:
        return await self._get_by(
            AdminUserModel.normalized_username == canonical_stable_code(username)
        )

    async def get_by_phone(self, phone: str) -> AdminUser | None:
        return await self._get_by(AdminUserModel.phone == phone)

    async def get_by_email(self, email: str) -> AdminUser | None:
        return await self._get_by(AdminUserModel.email == email)

    async def get_super_admin(self) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(AdminUserModel)
                .where(AdminUserModel.is_super.is_(True))
                .order_by(AdminUserModel.id.asc())
                .limit(1)
            )
            return admin_user_to_domain(row) if row else None

    async def list_users(self) -> Sequence[AdminUser]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(AdminUserModel)
                .where(AdminUserModel.is_super.is_(False))
                .order_by(AdminUserModel.id.asc())
            )
            return tuple(admin_user_to_domain(row) for row in rows)

    async def save(self, user: AdminUser) -> AdminUser:
        async with self._sessions() as session:
            row = (
                await session.get(AdminUserModel, user.id, with_for_update=True)
                if user.id
                else None
            )
            if row is None:
                row = AdminUserModel(
                    username=user.username,
                    normalized_username=canonical_stable_code(user.username),
                    password_hash=user.password_hash,
                )
                session.add(row)
            row.display_name = user.display_name
            row.phone = user.phone
            row.email = user.email
            row.status = user.status
            row.is_super = user.is_super
            row.token_version = user.token_version
            row.last_login_time = user.last_login_time
            row.created_tenant_id = user.created_tenant_id
            row.created_source = user.created_source
            row.created_by_admin_user_id = user.created_by_admin_user_id
            row.updated_by_admin_user_id = user.updated_by_admin_user_id
            row.password_hash = user.password_hash
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "Admin user username, phone, or email already exists.",
                ) from exc
            await session.refresh(row)
            return admin_user_to_domain(row)

    async def increment_token_version(
        self,
        user_id: str,
        *,
        updated_by_admin_user_id: str,
    ) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.get(AdminUserModel, user_id, with_for_update=True)
            if row is None:
                return None
            row.token_version += 1
            row.updated_by_admin_user_id = updated_by_admin_user_id
            await session.commit()
            await session.refresh(row)
            return admin_user_to_domain(row)

    async def update_self_profile(
        self,
        user_id: str,
        *,
        display_name: str | None | object = _UNSET,
        phone: str | None | object = _UNSET,
        email: str | None | object = _UNSET,
        updated_by_admin_user_id: str,
    ) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.get(AdminUserModel, user_id, with_for_update=True)
            if row is None or row.status != "active":
                return None
            if display_name is not _UNSET and isinstance(display_name, str):
                row.display_name = display_name
            if phone is not _UNSET:
                row.phone = phone if isinstance(phone, str) else None
            if email is not _UNSET:
                row.email = email if isinstance(email, str) else None
            row.updated_by_admin_user_id = updated_by_admin_user_id
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "Phone or email is already in use by another admin user.",
                ) from exc
            await session.refresh(row)
            return admin_user_to_domain(row)

    async def update_identity_fields(
        self,
        user_id: str,
        *,
        display_name: str | None | object = _UNSET,
        phone: str | None | object = _UNSET,
        email: str | None | object = _UNSET,
        status: str | None | object = _UNSET,
        updated_by_admin_user_id: str | None,
    ) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.get(AdminUserModel, user_id, with_for_update=True)
            if row is None:
                return None
            if display_name is not _UNSET and isinstance(display_name, str):
                row.display_name = display_name
            if phone is not _UNSET:
                row.phone = phone if isinstance(phone, str) else None
            if email is not _UNSET:
                row.email = email if isinstance(email, str) else None
            if status is not _UNSET and isinstance(status, str):
                row.status = status
            row.updated_by_admin_user_id = updated_by_admin_user_id
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "Phone or email is already in use by another admin user.",
                ) from exc
            await session.refresh(row)
            return admin_user_to_domain(row)

    async def reset_password_hash(
        self,
        user_id: str,
        *,
        password_hash: str,
        updated_by_admin_user_id: str | None,
    ) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.get(AdminUserModel, user_id, with_for_update=True)
            if row is None:
                return None
            row.password_hash = password_hash
            row.token_version += 1
            row.updated_by_admin_user_id = updated_by_admin_user_id
            await session.commit()
            await session.refresh(row)
            return admin_user_to_domain(row)

    async def update_self_password(
        self,
        user_id: str,
        *,
        password_hash: str,
        updated_by_admin_user_id: str,
    ) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.get(AdminUserModel, user_id, with_for_update=True)
            if row is None or row.status != "active":
                return None
            row.password_hash = password_hash
            row.token_version += 1
            row.updated_by_admin_user_id = updated_by_admin_user_id
            await session.commit()
            await session.refresh(row)
            return admin_user_to_domain(row)

    async def touch_last_login(self, user_id: str) -> None:
        async with self._sessions() as session:
            row = await session.get(AdminUserModel, user_id)
            if row is None:
                return
            row.last_login_time = utc_now()
            await session.commit()

    async def _get_by(self, condition: ColumnElement[bool]) -> AdminUser | None:
        async with self._sessions() as session:
            row = await session.scalar(select(AdminUserModel).where(condition))
            return admin_user_to_domain(row) if row else None
