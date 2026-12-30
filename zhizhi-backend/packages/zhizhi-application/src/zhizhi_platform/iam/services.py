"""致知 administrator authentication use cases."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from gewu_core.errors import ApplicationError, ApplicationErrorKind
from zhizhi_platform.iam.models import (
    AdminNavigationItem,
    AdminSessionUser,
    AdminUser,
)
from zhizhi_platform.iam.ports import (
    AdminSessionRepository,
    AdminUserRepository,
    IdentitySecurity,
    LoginThrottlePort,
    PasswordTransport,
)

ADMIN_NAVIGATION_ITEMS: tuple[AdminNavigationItem, ...] = (
    # 1. 平台管理（仅超级管理员 · 系统底座与运维）
    AdminNavigationItem(
        key="tenants",
        label="租户管理",
        path="/platform/tenants",
        permission_code="",
        super_only=True,
        group_key="platform-management",
        group_label="平台管理",
    ),
    AdminNavigationItem(
        key="roles",
        label="角色权限",
        path="/platform/roles",
        permission_code="",
        super_only=True,
        group_key="platform-management",
        group_label="平台管理",
    ),
    AdminNavigationItem(
        key="global-config",
        label="全局运行配置",
        path="/global-config",
        permission_code="",
        super_only=True,
        group_key="platform-management",
        group_label="平台管理",
    ),
    AdminNavigationItem(
        key="runtime-monitor",
        label="运行状态监控",
        path="/runtime-monitor",
        permission_code="",
        super_only=True,
        group_key="platform-management",
        group_label="平台管理",
    ),
    # 2. 全局资源库（仅超级管理员 · 全平台资产直达，零外层 Tab 套娃）
    AdminNavigationItem(
        key="global-models",
        label="模型库",
        path="/global/models",
        permission_code="",
        super_only=True,
        group_key="global-assets",
        group_label="全局资源库",
    ),
    AdminNavigationItem(
        key="global-data-sources",
        label="数据源库",
        path="/global/data-sources",
        permission_code="",
        super_only=True,
        group_key="global-assets",
        group_label="全局资源库",
    ),
    AdminNavigationItem(
        key="global-mcp",
        label="MCP 工具中心",
        path="/global/mcp",
        permission_code="",
        super_only=True,
        group_key="global-assets",
        group_label="全局资源库",
    ),
    AdminNavigationItem(
        key="global-prompts",
        label="系统提示词",
        path="/global/prompts",
        permission_code="",
        super_only=True,
        group_key="global-assets",
        group_label="全局资源库",
    ),
    AdminNavigationItem(
        key="global-variables",
        label="变量目录",
        path="/global/variables",
        permission_code="",
        super_only=True,
        group_key="global-assets",
        group_label="全局资源库",
    ),
    AdminNavigationItem(
        key="global-git",
        label="场景 Git 仓库",
        path="/global/git",
        permission_code="",
        super_only=True,
        group_key="global-assets",
        group_label="全局资源库",
    ),
    # 3. 租户与智能体（按当前租户生效 · 业务编排与默认运行绑定）
    AdminNavigationItem(
        key="agents",
        label="智能体管理",
        path="/agents",
        permission_code="llm.view",
        group_key="tenant-agents",
        group_label="租户与智能体",
    ),
    AdminNavigationItem(
        key="scenes",
        label="业务场景管理",
        path="/scenes",
        permission_code="scenes.view",
        group_key="tenant-agents",
        group_label="租户与智能体",
    ),
    AdminNavigationItem(
        key="skills",
        label="技能管理",
        path="/skills",
        permission_code="skills.view",
        group_key="tenant-agents",
        group_label="租户与智能体",
    ),
    AdminNavigationItem(
        key="tenant-defaults",
        label="默认模型与数据源",
        path="/tenant-defaults",
        permission_code="",
        permission_codes=("llm.view", "data_sources.view"),
        group_key="tenant-agents",
        group_label="租户与智能体",
    ),
    # 4. 组织与授权（按当前租户生效 · 组织树、账号与唯一授权入口）
    AdminNavigationItem(
        key="org",
        label="组织架构",
        path="/org",
        permission_code="org.view",
        group_key="org-governance",
        group_label="组织与授权",
    ),
    AdminNavigationItem(
        key="accounts",
        label="管理员账号",
        path="/accounts",
        permission_code="",
        permission_codes=("admins.view",),
        group_key="org-governance",
        group_label="组织与授权",
    ),
    AdminNavigationItem(
        key="resource-grants",
        label="统一资源授权",
        path="/resource-grants",
        permission_code="org.view",
        group_key="org-governance",
        group_label="组织与授权",
    ),
)


class AdminLoginBlockedError(Exception):
    """Raised when an administrator is temporarily blocked by throttling."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Admin login is temporarily blocked.")
        self.retry_after_seconds = retry_after_seconds


class AdminAuthService:
    """Handle admin login, session validation, profile, and credentials."""

    def __init__(
        self,
        *,
        user_repository: AdminUserRepository,
        session_repository: AdminSessionRepository,
        identity_security: IdentitySecurity,
        login_throttle: LoginThrottlePort,
        password_transport: PasswordTransport,
    ) -> None:
        self._user_repository = user_repository
        self._session_repository = session_repository
        self._identity_security = identity_security
        self._login_throttle = login_throttle
        self._password_transport = password_transport
        self._dummy_hash: str | None = None
        self._dummy_hash_lock = asyncio.Lock()

    def password_public_key_payload(self) -> dict[str, str]:
        return self._password_transport.public_key_payload()

    def decode_token(self, token: str) -> dict[str, Any]:
        return self._identity_security.decode_admin_token(token)

    async def login(
        self,
        *,
        username: str,
        encrypted_password: str,
        client_ip: str,
    ) -> dict[str, object]:
        decision = await self._login_throttle.check(client_ip, username)
        if decision.blocked:
            raise AdminLoginBlockedError(decision.retry_after_seconds)
        try:
            password = await self._password_transport.decrypt_async(encrypted_password)
            result = await self._login(username, password)
        except ValueError:
            await self._login_throttle.register_failure(client_ip, username)
            raise
        except ApplicationError as exc:
            if exc.kind in {
                ApplicationErrorKind.UNAUTHENTICATED,
                ApplicationErrorKind.FORBIDDEN,
            }:
                await self._login_throttle.register_failure(client_ip, username)
            raise
        await self._login_throttle.register_success(username)
        return result

    async def _login(self, username: str, password: str) -> dict[str, object]:
        user = await self._user_repository.get_by_username(username)
        if user is None:
            if self._dummy_hash is None:
                async with self._dummy_hash_lock:
                    if self._dummy_hash is None:
                        self._dummy_hash = await self._identity_security.hash_password_async(
                            "invalid-password-dummy"
                        )
            await self._identity_security.verify_password_async(password, self._dummy_hash)
            raise ApplicationError(ApplicationErrorKind.UNAUTHENTICATED, "用户名或密码错误。")
        valid = await self._identity_security.verify_password_async(password, user.password_hash)
        if not valid or user.status != "active":
            raise ApplicationError(ApplicationErrorKind.UNAUTHENTICATED, "用户名或密码错误。")
        await self._user_repository.touch_last_login(user.id)
        session_user = await self._session_repository.load_session_user(user)
        return {
            "token": self._identity_security.issue_admin_token(
                user_id=user.id,
                username=user.username,
                is_super=user.is_super,
                token_version=user.token_version,
            ),
            **_admin_session_payload(session_user),
        }

    async def load_session(self, *, user_id: str, token_version: int) -> AdminSessionUser:
        user = await self._user_repository.get_by_id(user_id)
        if user is None or user.status != "active":
            raise ApplicationError(
                ApplicationErrorKind.UNAUTHENTICATED,
                "Admin user does not exist or is inactive.",
            )
        if token_version != user.token_version:
            raise ApplicationError(
                ApplicationErrorKind.UNAUTHENTICATED,
                "Admin token has been revoked.",
            )
        return await self._session_repository.load_session_user(user)

    async def logout(self, session_user: AdminSessionUser) -> None:
        user = await self._require_current_user(session_user)
        increment = getattr(self._user_repository, "increment_token_version", None)
        if callable(increment):
            await increment(user.id, updated_by_admin_user_id=user.id)
            return
        await self._user_repository.save(
            user.model_copy(
                update={
                    "token_version": user.token_version + 1,
                    "updated_by_admin_user_id": user.id,
                }
            )
        )

    def me(self, session_user: AdminSessionUser) -> dict[str, object]:
        return {**_admin_session_payload(session_user), "is_super": session_user.is_super}

    async def update_profile(
        self,
        session_user: AdminSessionUser,
        *,
        display_name: str | None,
        phone: str | None,
        email: str | None,
    ) -> dict[str, object]:
        user = await self._require_current_user(session_user)
        next_phone = _normalize_phone(phone) if phone is not None else user.phone
        next_email = _normalize_email(email) if email is not None else user.email
        await self._ensure_unique_contact(user.id, phone=next_phone, email=next_email)
        next_display_name = display_name.strip() if display_name is not None else None
        atomic_update = getattr(self._user_repository, "update_self_profile", None)
        if callable(atomic_update):
            update_kwargs: dict[str, object] = {"updated_by_admin_user_id": user.id}
            if next_display_name is not None:
                update_kwargs["display_name"] = next_display_name
            if phone is not None:
                update_kwargs["phone"] = next_phone
            if email is not None:
                update_kwargs["email"] = next_email
            saved = await atomic_update(user.id, **update_kwargs)
            if saved is None:
                raise ApplicationError(
                    ApplicationErrorKind.UNAUTHENTICATED,
                    "Admin user does not exist or is inactive.",
                )
        else:
            saved = await self._user_repository.save(
                user.model_copy(
                    update={
                        "display_name": (
                            next_display_name if next_display_name is not None else user.display_name
                        ),
                        "phone": next_phone,
                        "email": next_email,
                        "updated_by_admin_user_id": user.id,
                    }
                )
            )
        return self.me(await self._session_repository.load_session_user(saved))

    async def change_password(
        self,
        session_user: AdminSessionUser,
        *,
        encrypted_current_password: str,
        encrypted_new_password: str,
    ) -> None:
        user = await self._require_current_user(session_user)
        decision = await self._login_throttle.check_key("password_change", user.id)
        if decision.blocked:
            raise ApplicationError(
                ApplicationErrorKind.RATE_LIMITED,
                f"密码校验失败次数过多，请在 {decision.retry_after_seconds} 秒后重试。",
            )
        current_password = await self._password_transport.decrypt_async(encrypted_current_password)
        new_password = await self._password_transport.decrypt_async(encrypted_new_password)
        if not await self._identity_security.verify_password_async(
            current_password, user.password_hash
        ):
            await self._login_throttle.register_key_failure("password_change", user.id)
            raise ApplicationError(ApplicationErrorKind.FORBIDDEN, "当前密码错误。")
        await self._login_throttle.clear_key("password_change", user.id)
        if len(new_password) < 12 or len(new_password) > 256:
            raise ApplicationError(
                ApplicationErrorKind.INVALID_INPUT, "新密码长度应为 12 至 256 位。"
            )
        new_hash = await self._identity_security.hash_password_async(new_password)
        atomic_password = getattr(self._user_repository, "update_self_password", None)
        if callable(atomic_password):
            saved = await atomic_password(
                user.id,
                password_hash=new_hash,
                updated_by_admin_user_id=user.id,
            )
            if saved is None:
                raise ApplicationError(
                    ApplicationErrorKind.UNAUTHENTICATED,
                    "Admin user does not exist or is inactive.",
                )
            return
        await self._user_repository.save(
            user.model_copy(
                update={
                    "password_hash": new_hash,
                    "token_version": user.token_version + 1,
                    "updated_by_admin_user_id": user.id,
                }
            )
        )

    def navigation(self, session_user: AdminSessionUser) -> list[dict[str, object]]:
        return _visible_navigation(session_user)

    async def _require_current_user(self, session_user: AdminSessionUser) -> AdminUser:
        user = await self._user_repository.get_by_id(session_user.user.id)
        if user is None:
            raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "Admin user does not exist.")
        return user

    async def _ensure_unique_contact(
        self,
        current_user_id: str,
        *,
        phone: str | None,
        email: str | None,
    ) -> None:
        if phone:
            existing = await self._user_repository.get_by_phone(phone)
            if existing is not None and existing.id != current_user_id:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "手机号已被其他管理员账号使用。",
                )
        if email:
            existing = await self._user_repository.get_by_email(email)
            if existing is not None and existing.id != current_user_id:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "邮箱已被其他管理员账号使用。",
                )


def _admin_session_payload(session_user: AdminSessionUser) -> dict[str, object]:
    return {
        "user": session_user.user.model_dump(mode="json", exclude={"password_hash"}),
        "roles": [role.model_dump(mode="json") for role in session_user.roles],
        "permissions": [
            permission.model_dump(mode="json") for permission in session_user.permissions
        ],
        "tenant_members": [
            member.model_dump(mode="json") for member in session_user.tenant_members
        ],
        "navigation": _visible_navigation(session_user),
    }


def _visible_navigation(session_user: AdminSessionUser) -> list[dict[str, object]]:
    if session_user.is_super:
        items: Sequence[AdminNavigationItem] = ADMIN_NAVIGATION_ITEMS
    else:
        permission_codes = set(session_user.permission_codes)
        items = tuple(
            item
            for item in ADMIN_NAVIGATION_ITEMS
            if not item.super_only
            and bool(
                set(
                    item.permission_codes
                    or ((item.permission_code,) if item.permission_code else ())
                )
                & permission_codes
            )
        )
    return [item.model_dump(mode="json") for item in items]


def _normalize_phone(phone: str | None) -> str | None:
    normalized = (phone or "").strip()
    return normalized or None


def _normalize_email(email: str | None) -> str | None:
    normalized = (email or "").strip().lower()
    return normalized or None
