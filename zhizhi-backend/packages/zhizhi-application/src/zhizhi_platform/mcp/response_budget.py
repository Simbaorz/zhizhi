"""Process-local admission for buffered MCP responses, separate from image budgets."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

from gewu_core.concurrency import (
    WeightedCapacityExceededError,
    WeightedCapacityLimiter,
    WeightedCapacityReservation,
    finish_before_cancelling,
)

RESPONSE_CHUNK_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
RESPONSE_MEMORY_FACTOR = 3
DEFAULT_MCP_RESPONSE_BUDGET_BYTES = 128 * 1024 * 1024
DEFAULT_MCP_RESPONSE_ADMISSION_TIMEOUT_SECONDS = 2.0


class McpResponseBuffer:
    def __init__(self, limiter: WeightedCapacityLimiter) -> None:
        self._limiter = limiter
        self._reservation: WeightedCapacityReservation | None = None
        self._extra_reservations: list[WeightedCapacityReservation] = []
        self._closed = False

    async def charge(self, byte_count: int) -> None:
        if self._closed:
            raise RuntimeError("MCP response buffer has already closed.")
        if not byte_count:
            return
        units = byte_count * RESPONSE_MEMORY_FACTOR
        if units > self._limiter.capacity:
            raise WeightedCapacityExceededError("MCP response buffer capacity is exhausted.")
        reservation = await self._limiter.acquire(units)
        if self._closed:
            await finish_before_cancelling(reservation.release())
            raise RuntimeError("MCP response buffer closed during admission.")
        if self._reservation is None:
            self._reservation = reservation
        elif hasattr(self._reservation, "_units") and hasattr(reservation, "_units"):
            # Coalesce chunk reservations into one release cycle on close.
            self._reservation._units += reservation._units
            reservation._released = True
        else:
            self._extra_reservations.append(reservation)

    async def aclose(self) -> None:
        self._closed = True
        await finish_before_cancelling(self._release())

    async def _release(self) -> None:
        if self._reservation is not None:
            reservation = self._reservation
            self._reservation = None
            await reservation.release()
        while self._extra_reservations:
            await self._extra_reservations.pop().release()


class McpResponseBudget:
    def __init__(
        self,
        *,
        capacity_bytes: int = DEFAULT_MCP_RESPONSE_BUDGET_BYTES,
        admission_timeout_seconds: float = DEFAULT_MCP_RESPONSE_ADMISSION_TIMEOUT_SECONDS,
    ) -> None:
        self._limiter = WeightedCapacityLimiter(
            name="MCP response buffers",
            capacity=capacity_bytes,
            admission_timeout_seconds=admission_timeout_seconds,
        )
        self._current: ContextVar[McpResponseBuffer | None] = ContextVar(
            "zhizhi_mcp_response_buffer", default=None
        )

    @property
    def used_bytes(self) -> int:
        return self._limiter.used

    @property
    def capacity_bytes(self) -> int:
        return self._limiter.capacity

    @property
    def current(self) -> McpResponseBuffer:
        buffer = self._current.get()
        if buffer is None:
            raise RuntimeError("MCP calls require a response buffer lifetime.")
        return buffer

    @asynccontextmanager
    async def open(self) -> AsyncIterator[McpResponseBuffer]:
        buffer = McpResponseBuffer(self._limiter)
        token = self._current.set(buffer)
        try:
            yield buffer
        finally:
            self._current.reset(token)
            await buffer.aclose()
