from __future__ import annotations

import asyncio
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from zhizhi_platform.data_source.domain import DataSourceConfig
from zhizhi_platform.data_source.pools import DataSourcePools
from zhizhi_platform.data_source.settings import DataMcpServerSettings


class FakeEngine:
    disposed = False

    async def dispose(self) -> None:
        self.disposed = True


def config(key: str, **values) -> DataSourceConfig:
    return DataSourceConfig(
        id=key,
        source_key=key,
        tag=key.upper(),
        host="db",
        database="db",
        username="reader",
        pool_size=1,
        **values,
    )


async def test_pools_are_lazy_reused_and_revision_change_drains_inflight_queries() -> None:
    created: list[FakeEngine] = []

    def factory(_source: DataSourceConfig) -> AsyncEngine:
        engine = FakeEngine()
        created.append(engine)
        return cast(AsyncEngine, engine)

    pools = DataSourcePools(factory, DataMcpServerSettings(max_pool_capacity=2, max_active_pools=2))
    assert created == []
    async with pools.lease(config("orders")) as first:
        async with pools.lease(config("orders")) as same:
            assert first is same
        async with pools.lease(config("orders", connection_revision=2)) as new:
            assert new is not first
            assert not created[0].disposed
        assert not created[0].disposed
    assert created[0].disposed
    with pytest.raises(RuntimeError):
        async with pools.lease(config("orders")):
            pass
    await pools.close()
    assert all(engine.disposed for engine in created)


async def test_capacity_waits_for_leases_and_evicts_only_idle_pools() -> None:
    created: list[FakeEngine] = []

    def factory(_source: DataSourceConfig) -> AsyncEngine:
        engine = FakeEngine()
        created.append(engine)
        return cast(AsyncEngine, engine)

    pools = DataSourcePools(factory, DataMcpServerSettings(max_pool_capacity=1, max_active_pools=1))
    async with pools.lease(config("orders")):
        with pytest.raises(TimeoutError):
            async with pools.lease(config("customers", pool_timeout_seconds=0.01)):
                pass
        assert not created[0].disposed
    async with pools.lease(config("customers")):
        assert created[0].disposed
    await pools.close()


async def test_cancelled_waiter_does_not_leak_capacity() -> None:
    pools = DataSourcePools(
        lambda _source: cast(AsyncEngine, FakeEngine()), DataMcpServerSettings(max_pool_capacity=1)
    )
    async with pools.lease(config("orders")):

        async def wait() -> None:
            async with pools.lease(config("other")):
                pass

        task = asyncio.create_task(wait())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with pools.lease(config("other")):
        pass
    await pools.close()


async def test_retire_and_reactivate_under_load_disposes_old_engine_not_replacement() -> None:
    created: list[FakeEngine] = []

    def factory(_source: DataSourceConfig) -> AsyncEngine:
        engine = FakeEngine()
        created.append(engine)
        return cast(AsyncEngine, engine)

    pools = DataSourcePools(factory, DataMcpServerSettings(max_pool_capacity=4, max_active_pools=4))
    async with pools.lease(config("orders", connection_revision=1)) as old_engine:
        # Deactivate while in-flight
        await pools.retire("orders")
        assert not created[0].disposed
        # Re-activate with the same revision while old lease is still active
        async with pools.lease(config("orders", connection_revision=1)) as new_engine:
            assert new_engine is not old_engine
            assert not created[0].disposed
            assert not created[1].disposed
        # Replacement engine stays alive (idle in active pool)
        assert not created[1].disposed
    # Once old lease exits, old draining engine is disposed while replacement stays intact
    assert created[0].disposed
    assert not created[1].disposed
    await pools.close()
    assert created[1].disposed


async def test_shielded_disposal_completes_even_when_evicting_waiter_times_out() -> None:
    dispose_started = asyncio.Event()
    allow_finish = asyncio.Event()
    dispose_completed = asyncio.Event()

    class SlowDisposeEngine:
        async def dispose(self) -> None:
            dispose_started.set()
            await allow_finish.wait()
            dispose_completed.set()

    created: list[SlowDisposeEngine] = []

    def factory(_source: DataSourceConfig) -> AsyncEngine:
        engine = SlowDisposeEngine()
        created.append(engine)
        return cast(AsyncEngine, engine)

    pools = DataSourcePools(factory, DataMcpServerSettings(max_pool_capacity=1, max_active_pools=1))
    async with pools.lease(config("orders")):
        pass

    with pytest.raises(TimeoutError):
        async with pools.lease(config("customers", pool_timeout_seconds=0.02)):
            pass

    assert dispose_started.is_set()
    assert not dispose_completed.is_set()
    allow_finish.set()
    await asyncio.wait_for(dispose_completed.wait(), timeout=1.0)
    await pools.close()


async def test_retire_and_reap_continue_disposing_other_pools_when_one_fails() -> None:
    class FlakyEngine:
        def __init__(self, fail: bool) -> None:
            self.fail = fail
            self.disposed = False

        async def dispose(self) -> None:
            self.disposed = True
            if self.fail:
                raise RuntimeError("dispose boom")

    engines: dict[str, FlakyEngine] = {}

    def factory(source: DataSourceConfig) -> AsyncEngine:
        engine = FlakyEngine(fail=source.id.startswith("bad"))
        engines[f"{source.id}:{source.connection_revision}"] = engine
        return cast(AsyncEngine, engine)

    pools = DataSourcePools(
        factory,
        DataMcpServerSettings(max_pool_capacity=10, max_active_pools=10, idle_pool_seconds=1.0),
    )
    async with pools.lease(config("bad_retire", connection_revision=1)):
        pass
    # Inject a second pool directly under the same source_id so retire() disposes both
    second = FlakyEngine(fail=False)
    engines["bad_retire:2"] = second
    pools._pools[("bad_retire", 2)] = type(pools._pools[("bad_retire", 1)])(
        engine=cast(AsyncEngine, second),
        capacity=1,
    )
    await pools.retire("bad_retire")
    assert engines["bad_retire:1"].disposed
    assert engines["bad_retire:2"].disposed
    assert "bad_retire" not in pools._latest_revision

    async with pools.lease(config("bad_reap")):
        pass
    async with pools.lease(config("good_reap")):
        pass
    for pool in pools._pools.values():
        pool.last_used = 0.0
    await pools.reap()
    assert engines["bad_reap:1"].disposed
    assert engines["good_reap:1"].disposed
    await pools.close()
