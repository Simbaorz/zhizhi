"""Lazy, capacity-bounded async database engines with leased generation draining."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from time import monotonic

from pydantic import BaseModel, ConfigDict, SkipValidation
from sqlalchemy.ext.asyncio import AsyncEngine

from zhizhi_platform.data_source.domain import DataSourceConfig
from zhizhi_platform.data_source.settings import DataMcpServerSettings

logger = logging.getLogger(__name__)


class _Pool(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    engine: SkipValidation[AsyncEngine]
    capacity: int
    active: int = 0
    last_used: float = 0.0
    draining: bool = False


class DataSourcePools:
    def __init__(
        self, factory: Callable[[DataSourceConfig], AsyncEngine], settings: DataMcpServerSettings
    ) -> None:
        self._factory = factory
        self._settings = settings
        self._pools: dict[tuple[str, int], _Pool] = {}
        self._draining: list[tuple[tuple[str, int], _Pool]] = []
        self._condition = asyncio.Condition()
        self._closing = False
        self._latest_revision: dict[str, int] = {}

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple({key[0] for key in self._pools} | {key[0] for key, _ in self._draining})

    def snapshot(self) -> tuple[dict[str, int | str | bool], ...]:
        """Return a lock-free point-in-time snapshot of leased business pools."""
        entries = list(self._pools.items()) + list(self._draining)
        return tuple(
            {
                "source_id": key[0],
                "revision": key[1],
                "capacity": pool.capacity,
                "active": pool.active,
                "draining": pool.draining,
            }
            for key, pool in entries
        )

    def _total_pool_count(self) -> int:
        return len(self._pools) + len(self._draining)

    def _total_capacity(self) -> int:
        return sum(item.capacity for item in self._pools.values()) + sum(
            item.capacity for _, item in self._draining
        )

    async def _dispose_pool(self, pool: _Pool) -> None:
        dispose_task = asyncio.create_task(pool.engine.dispose())
        try:
            await asyncio.shield(dispose_task)
        except asyncio.CancelledError:
            dispose_task.add_done_callback(self._log_background_dispose_error)
            raise

    @staticmethod
    def _log_background_dispose_error(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning(
                "Background data-source pool disposal failed error_type=%s",
                type(exc).__name__,
            )

    async def _dispose(self, key: tuple[str, int]) -> None:
        pool = self._pools.pop(key, None)
        if pool is None:
            return
        await self._dispose_pool(pool)

    async def _mark_draining(self, key: tuple[str, int]) -> None:
        pool = self._pools.pop(key, None)
        if pool is None:
            return
        pool.draining = True
        if not pool.active:
            await self._dispose_pool(pool)
        else:
            self._draining.append((key, pool))

    @asynccontextmanager
    async def lease(self, source: DataSourceConfig) -> AsyncIterator[AsyncEngine]:
        key = (source.id, source.connection_revision)
        if source.pool_size > self._settings.max_pool_capacity:
            raise ValueError("Source pool capacity exceeds this MCP process's budget.")
        async with asyncio.timeout(source.pool_timeout_seconds):
            async with self._condition:
                while True:
                    if self._closing:
                        raise RuntimeError("Data-source service is shutting down.")
                    if source.connection_revision < self._latest_revision.get(source.id, 0):
                        raise RuntimeError(
                            "Source configuration is stale; refresh it before querying."
                        )
                    self._latest_revision[source.id] = source.connection_revision
                    for old_key in tuple(self._pools):
                        if old_key[0] == source.id and old_key != key:
                            await self._mark_draining(old_key)
                    pool = self._pools.get(key)
                    if pool is not None and not pool.draining:
                        break
                    used = self._total_capacity()
                    if (
                        self._total_pool_count() < self._settings.max_active_pools
                        and used + source.pool_size <= self._settings.max_pool_capacity
                    ):
                        pool = _Pool(
                            engine=self._factory(source),
                            capacity=source.pool_size,
                            last_used=monotonic(),
                        )
                        self._pools[key] = pool
                        break
                    idle = sorted(
                        (item.last_used, item_key)
                        for item_key, item in self._pools.items()
                        if not item.active
                    )
                    if idle:
                        await self._dispose(idle[0][1])
                        continue
                    await self._condition.wait()
                pool.active += 1
        try:
            yield pool.engine
        finally:
            # Cancellation of the query must not interrupt lease accounting/disposal.
            async def release() -> None:
                async with self._condition:
                    pool.active -= 1
                    pool.last_used = monotonic()
                    try:
                        if pool.draining and not pool.active:
                            if self._pools.get(key) is pool:
                                self._pools.pop(key, None)
                            self._draining = [
                                item for item in self._draining if item[1] is not pool
                            ]
                            await self._dispose_pool(pool)
                    finally:
                        self._condition.notify_all()

            await asyncio.shield(release())

    async def retire(self, source_id: str, revision: int | None = None) -> None:
        async with self._condition:
            try:
                for key in tuple(self._pools):
                    if key[0] == source_id and (revision is None or key[1] != revision):
                        try:
                            await self._mark_draining(key)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "Failed to dispose retired data-source pool source_id=%s revision=%s error_type=%s",
                                key[0],
                                key[1],
                                type(exc).__name__,
                            )
                if revision is None and not any(k[0] == source_id for k, _ in self._draining):
                    self._latest_revision.pop(source_id, None)
            finally:
                self._condition.notify_all()

    async def reap(self) -> None:
        async with self._condition:
            try:
                for key, pool in tuple(self._pools.items()):
                    if (
                        not pool.active
                        and monotonic() - pool.last_used >= self._settings.idle_pool_seconds
                    ):
                        try:
                            await self._dispose(key)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "Failed to dispose idle data-source pool source_id=%s revision=%s error_type=%s",
                                key[0],
                                key[1],
                                type(exc).__name__,
                            )
            finally:
                self._condition.notify_all()

    async def close(self) -> None:
        async with self._condition:
            self._closing = True
            for pool in self._pools.values():
                pool.draining = True
            self._condition.notify_all()
            timed_out: TimeoutError | None = None
            try:
                async with asyncio.timeout(self._settings.shutdown_timeout_seconds):
                    await self._condition.wait_for(
                        lambda: not any(pool.active for pool in self._pools.values())
                        and not any(pool.active for _, pool in self._draining)
                    )
            except TimeoutError as exc:
                timed_out = exc
            first_error: BaseException | None = None
            for key in tuple(self._pools):
                try:
                    await self._dispose(key)
                except BaseException as exc:  # noqa: BLE001
                    if first_error is None:
                        first_error = exc
            draining_snapshot = tuple(self._draining)
            self._draining.clear()
            for _, pool in draining_snapshot:
                try:
                    await self._dispose_pool(pool)
                except BaseException as exc:  # noqa: BLE001
                    if first_error is None:
                        first_error = exc
            if timed_out is not None:
                raise timed_out
            if first_error is not None:
                raise first_error
