"""Transactional prompt CRUD with versions, two-level groups, and reference-safe deletion."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gewu_core import ApplicationError, ApplicationErrorKind
from gewu_core.database import db_now
from zhizhi_platform.prompt_management.domain import (
    VARIABLE_TOKEN,
    Fragment,
    FragmentGroup,
    FragmentGroupWrite,
    FragmentWrite,
    PromptItem,
    PromptReference,
    PromptWrite,
    SimulationContext,
    SystemPromptDefinition,
)
from zhizhi_platform.prompt_management.models import (
    PromptFragmentGroupModel,
    PromptFragmentModel,
    SystemPromptItemModel,
    SystemPromptModel,
)
from zhizhi_platform.prompt_management.rendering import PromptPreview, render
from zhizhi_platform.variables import CustomVariableModel, require_custom_keys


class PromptLibrary(BaseModel):
    model_config = ConfigDict(frozen=True)
    groups: tuple[FragmentGroup, ...] = ()
    fragments: tuple[Fragment, ...]
    prompts: tuple[SystemPromptDefinition, ...]


def conflict(detail: str = "记录已变更或名称重复，请刷新后重试。") -> ApplicationError:
    return ApplicationError(ApplicationErrorKind.CONFLICT, detail)


class PromptRepository:
    def __init__(self, sessions: Callable[[], AsyncSession]) -> None:
        self.sessions = sessions
        self._root_group_lock = asyncio.Lock()

    @asynccontextmanager
    async def _maybe_lock_root_group(self, parent_id: str | None) -> AsyncIterator[None]:
        if parent_id is None:
            async with self._root_group_lock:
                yield
        else:
            yield

    async def library(self, *, session: AsyncSession | None = None) -> PromptLibrary:
        if session is None:
            async with self.sessions() as own_session:
                return await self._load_library(own_session)
        return await self._load_library(session)

    async def _load_library(self, session: AsyncSession) -> PromptLibrary:
        groups = tuple(
            await session.scalars(
                select(PromptFragmentGroupModel).order_by(
                    PromptFragmentGroupModel.parent_id.is_not(None),
                    PromptFragmentGroupModel.sort_order,
                    PromptFragmentGroupModel.name,
                    PromptFragmentGroupModel.id,
                )
            )
        )
        prompts = tuple(
            await session.scalars(
                select(SystemPromptModel).order_by(SystemPromptModel.name, SystemPromptModel.id)
            )
        )
        fragments = tuple(
            await session.scalars(
                select(PromptFragmentModel).order_by(
                    PromptFragmentModel.name, PromptFragmentModel.id
                )
            )
        )
        items = tuple(
            await session.scalars(
                select(SystemPromptItemModel).order_by(
                    SystemPromptItemModel.section, SystemPromptItemModel.position
                )
            )
        )
        references: dict[str, dict[str, PromptReference]] = {}
        prompt_names = {row.id: row.name for row in prompts}
        for item in items:
            if item.fragment_id and item.prompt_id in prompt_names:
                references.setdefault(item.fragment_id, {})[item.prompt_id] = PromptReference(
                    id=item.prompt_id, name=prompt_names[item.prompt_id]
                )
        return PromptLibrary(
            groups=tuple(group_from_row(row) for row in groups),
            fragments=tuple(
                fragment_from_row(row, tuple(references.get(row.id, {}).values()))
                for row in fragments
            ),
            prompts=tuple(
                prompt_from_row(row, tuple(item for item in items if item.prompt_id == row.id))
                for row in prompts
            ),
        )

    async def save_group(
        self, group_id: str | None, value: FragmentGroupWrite, admin_id: str
    ) -> FragmentGroup:
        try:
            async with self._maybe_lock_root_group(value.parent_id):
                async with self.sessions() as session, session.begin():
                    if value.parent_id is None:
                        await session.scalars(
                            select(PromptFragmentGroupModel.id)
                            .where(PromptFragmentGroupModel.parent_id.is_(None))
                            .order_by(PromptFragmentGroupModel.id.asc())
                            .with_for_update()
                        )
                    lock_ids = sorted(
                        {item for item in (group_id, value.parent_id) if item is not None}
                    )
                    locked: dict[str, PromptFragmentGroupModel] = {}
                    if lock_ids:
                        rows = await session.scalars(
                            select(PromptFragmentGroupModel)
                            .where(PromptFragmentGroupModel.id.in_(lock_ids))
                            .order_by(PromptFragmentGroupModel.id)
                            .with_for_update()
                        )
                        locked = {item.id: item for item in rows}
                    row = locked.get(group_id) if group_id else None
                    _check_version(row, group_id, value.version)
                    if value.parent_id is not None:
                        if group_id and value.parent_id == group_id:
                            raise ApplicationError(
                                ApplicationErrorKind.INVALID_INPUT,
                                "分组不能将自身设为父分组。",
                            )
                        parent = locked.get(value.parent_id)
                        if parent is None:
                            raise ApplicationError(
                                ApplicationErrorKind.INVALID_INPUT,
                                "所选父分组不存在。",
                            )
                        if parent.parent_id is not None:
                            raise ApplicationError(
                                ApplicationErrorKind.INVALID_INPUT,
                                "片段分组最多支持两级，不能在子分组下继续创建子分组。",
                            )
                        if row is not None:
                            child = await session.scalar(
                                select(PromptFragmentGroupModel.id)
                                .where(PromptFragmentGroupModel.parent_id == row.id)
                                .limit(1)
                            )
                            if child is not None:
                                raise ApplicationError(
                                    ApplicationErrorKind.INVALID_INPUT,
                                    "该分组下已有子分组，不能移动为子分组。",
                                )
                    sibling_filter = (
                        PromptFragmentGroupModel.parent_id.is_(None)
                        if value.parent_id is None
                        else PromptFragmentGroupModel.parent_id == value.parent_id
                    )
                    duplicate_query = select(PromptFragmentGroupModel.id).where(
                        sibling_filter,
                        PromptFragmentGroupModel.name == value.name,
                    )
                    if group_id:
                        duplicate_query = duplicate_query.where(
                            PromptFragmentGroupModel.id != group_id
                        )
                    if await session.scalar(duplicate_query.with_for_update().limit(1)) is not None:
                        raise conflict("同级分组名称不能重复。")
                    if row is None:
                        row = PromptFragmentGroupModel(version=0)
                        session.add(row)
                    row.name = value.name
                    row.parent_id = value.parent_id
                    row.parent_key = value.parent_id or ""
                    row.sort_order = value.sort_order
                    row.version += 1
                    row.updated_by_admin_user_id, row.update_time = admin_id, db_now()
                    await session.flush()
                    return group_from_row(row)
        except IntegrityError as exc:
            raise conflict() from exc

    async def delete_group(self, group_id: str, version: int) -> None:
        try:
            async with self.sessions() as session, session.begin():
                row = await session.get(PromptFragmentGroupModel, group_id, with_for_update=True)
                _check_version(row, group_id, version)
                child = await session.scalar(
                    select(PromptFragmentGroupModel.id)
                    .where(PromptFragmentGroupModel.parent_id == group_id)
                    .limit(1)
                )
                if child is not None:
                    raise conflict("该分组下仍有子分组，请先删除或移出子分组。")
                fragment = await session.scalar(
                    select(PromptFragmentModel.id)
                    .where(PromptFragmentModel.group_id == group_id)
                    .limit(1)
                )
                if fragment is not None:
                    raise conflict("该分组下仍有提示词片段，请先移出或删除组内片段。")
                assert row is not None
                await session.delete(row)
        except IntegrityError as exc:
            raise conflict("该分组仍被子分组或片段引用，请刷新后重试。") from exc

    async def save_fragment(
        self, fragment_id: str | None, value: FragmentWrite, admin_id: str
    ) -> Fragment:
        try:
            async with self.sessions() as session, session.begin():
                await require_custom_keys(session, set(VARIABLE_TOKEN.findall(value.content)))
                if value.group_id is not None:
                    group = await session.get(
                        PromptFragmentGroupModel, value.group_id, with_for_update=True
                    )
                    if group is None:
                        raise ApplicationError(
                            ApplicationErrorKind.INVALID_INPUT,
                            "所选片段分组不存在。",
                        )
                row = (
                    await session.get(PromptFragmentModel, fragment_id, with_for_update=True)
                    if fragment_id
                    else None
                )
                _check_version(row, fragment_id, value.version)
                if (
                    row is not None
                    and row.status == "active"
                    and value.status != "active"
                    and await self._references(session, row.id)
                ):
                    raise conflict("片段仍被系统提示词引用，请先解除引用后再停用。")
                if row is None:
                    row = PromptFragmentModel(version=0)
                    session.add(row)
                row.name, row.description = value.name, value.description
                row.group_id = value.group_id
                row.content, row.tags, row.status = value.content, list(value.tags), value.status
                row.version += 1
                row.updated_by_admin_user_id, row.update_time = admin_id, db_now()
                await session.flush()
                references = await self._references(session, row.id)
                return fragment_from_row(row, references)
        except IntegrityError as exc:
            raise conflict() from exc

    async def save_prompt(
        self, prompt_id: str | None, value: PromptWrite, admin_id: str
    ) -> SystemPromptDefinition:
        try:
            async with self.sessions() as session, session.begin():
                await require_custom_keys(
                    session,
                    {
                        key
                        for item in (*value.static_items, *value.dynamic_items)
                        for key in VARIABLE_TOKEN.findall(item.content)
                    },
                )
                row = (
                    await session.get(SystemPromptModel, prompt_id, with_for_update=True)
                    if prompt_id
                    else None
                )
                _check_version(row, prompt_id, value.version)
                if (
                    row is not None
                    and row.status == "active"
                    and value.status != "active"
                    and await self._prompt_in_use(session, row.id)
                ):
                    raise conflict("系统提示词仍被 Agent 引用，请先修改 Agent 配置后再停用。")
                ids = sorted(
                    {
                        item.fragment_id
                        for item in (*value.static_items, *value.dynamic_items)
                        if item.fragment_id
                    }
                )
                if ids:
                    fragments = tuple(
                        await session.scalars(
                            select(PromptFragmentModel)
                            .where(PromptFragmentModel.id.in_(ids))
                            .order_by(PromptFragmentModel.id)
                            .with_for_update()
                        )
                    )
                    if {item.id for item in fragments if item.status == "active"} != set(ids):
                        raise ApplicationError(
                            ApplicationErrorKind.INVALID_INPUT,
                            "引用的片段不存在或已停用，请调整组合项。",
                        )
                if row is None:
                    row = SystemPromptModel(version=0)
                    session.add(row)
                row.name, row.description, row.status = value.name, value.description, value.status
                row.version += 1
                row.updated_by_admin_user_id, row.update_time = admin_id, db_now()
                await session.flush()
                await session.execute(
                    delete(SystemPromptItemModel).where(SystemPromptItemModel.prompt_id == row.id)
                )
                items = _item_rows(row.id, value)
                session.add_all(items)
                await session.flush()
                return prompt_from_row(row, items)
        except IntegrityError as exc:
            raise conflict() from exc

    async def delete_fragment(self, fragment_id: str, version: int) -> None:
        try:
            async with self.sessions() as session, session.begin():
                row = await session.get(PromptFragmentModel, fragment_id, with_for_update=True)
                _check_version(row, fragment_id, version)
                if await self._references(session, fragment_id):
                    raise conflict("片段仍被系统提示词引用，请先解除引用或转为临时文本。")
                assert row is not None
                await session.delete(row)
        except IntegrityError as exc:
            raise conflict("片段仍被引用，请刷新后重试。") from exc

    async def delete_prompt(self, prompt_id: str, version: int) -> None:
        from zhizhi_platform.resource_access.models import ResourceGrantModel

        async with self.sessions() as session, session.begin():
            row = await session.get(SystemPromptModel, prompt_id, with_for_update=True)
            _check_version(row, prompt_id, version)
            if await self._prompt_in_use(session, prompt_id):
                raise conflict("系统提示词仍被 Agent 引用，请先修改 Agent 配置。")
            await session.execute(
                delete(ResourceGrantModel).where(
                    ResourceGrantModel.resource_type == "system_prompt",
                    ResourceGrantModel.resource_id == prompt_id,
                )
            )
            await session.execute(
                delete(SystemPromptItemModel).where(SystemPromptItemModel.prompt_id == prompt_id)
            )
            assert row is not None
            await session.delete(row)

    async def preview(self, value: PromptWrite, context: SimulationContext) -> PromptPreview:
        ids = {
            item.fragment_id
            for item in (*value.static_items, *value.dynamic_items)
            if item.fragment_id
        }
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(PromptFragmentModel).where(PromptFragmentModel.id.in_(ids))
                )
                if ids
                else ()
            )
            custom = {
                row.key: row.value for row in await session.scalars(select(CustomVariableModel))
            }
            return render(
                value,
                {row.id: fragment_from_row(row) for row in rows},
                context,
                custom_variables=custom,
            )

    async def _prompt_in_use(self, session: AsyncSession, prompt_id: str) -> bool:
        from zhizhi_platform.agents.models import AgentModel

        configs = await session.scalars(select(AgentModel.config))
        for raw in configs:
            if not isinstance(raw, dict):
                continue
            main = raw.get("main")
            if isinstance(main, dict) and main.get("prompt_id") == prompt_id:
                return True
            subagents = raw.get("subagents")
            if isinstance(subagents, list) and any(
                isinstance(child, dict) and child.get("prompt_id") == prompt_id
                for child in subagents
            ):
                return True
        return False

    async def _references(
        self, session: AsyncSession, fragment_id: str
    ) -> tuple[PromptReference, ...]:
        rows = (
            await session.execute(
                select(SystemPromptModel.id, SystemPromptModel.name)
                .join(
                    SystemPromptItemModel, SystemPromptItemModel.prompt_id == SystemPromptModel.id
                )
                .where(SystemPromptItemModel.fragment_id == fragment_id)
                .distinct()
                .order_by(SystemPromptModel.name)
            )
        ).all()
        return tuple(PromptReference(id=row.id, name=row.name) for row in rows)


def _check_version(
    row: PromptFragmentGroupModel | PromptFragmentModel | SystemPromptModel | None,
    identity: str | None,
    version: int,
) -> None:
    if identity and row is None:
        raise ApplicationError(ApplicationErrorKind.NOT_FOUND, "记录不存在或已删除。")
    if (row.version if row is not None else 0) != version:
        raise conflict("记录已变更，请刷新后重试。")


def group_from_row(row: PromptFragmentGroupModel) -> FragmentGroup:
    return FragmentGroup(
        id=row.id,
        name=row.name,
        parent_id=row.parent_id,
        sort_order=row.sort_order,
        version=row.version,
        update_time=row.update_time,
    )


def fragment_from_row(
    row: PromptFragmentModel, references: tuple[PromptReference, ...] = ()
) -> Fragment:
    return Fragment(
        id=row.id,
        name=row.name,
        description=row.description,
        group_id=row.group_id,
        content=row.content,
        tags=tuple(row.tags),
        status=row.status,  # type: ignore[arg-type]
        version=row.version,
        update_time=row.update_time,
        references=references,
    )


def prompt_from_row(
    row: SystemPromptModel, items: tuple[SystemPromptItemModel, ...]
) -> SystemPromptDefinition:
    def section(name: str) -> tuple[PromptItem, ...]:
        return tuple(
            PromptItem(
                key=item.item_key,
                label=item.label,
                fragment_id=item.fragment_id,
                content=item.content,
                condition_key=item.condition_key,
                negate=item.negate,
            )
            for item in sorted(items, key=lambda item: item.position)
            if item.section == name
        )

    return SystemPromptDefinition(
        id=row.id,
        name=row.name,
        description=row.description,
        status=row.status,  # type: ignore[arg-type]
        version=row.version,
        update_time=row.update_time,
        static_items=section("static"),
        dynamic_items=section("dynamic"),
    )


def _item_rows(prompt_id: str, value: PromptWrite) -> tuple[SystemPromptItemModel, ...]:
    return tuple(
        SystemPromptItemModel(
            prompt_id=prompt_id,
            item_key=item.key,
            section=section,
            position=index,
            label=item.label,
            fragment_id=item.fragment_id,
            content=item.content,
            condition_key=item.condition_key,
            negate=item.negate,
        )
        for section, items in (("static", value.static_items), ("dynamic", value.dynamic_items))
        for index, item in enumerate(items)
    )
