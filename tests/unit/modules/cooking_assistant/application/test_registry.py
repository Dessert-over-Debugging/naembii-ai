"""프로세스 로컬 연결 등록소의 제한과 정리를 확인합니다."""

import asyncio

import pytest

from naembii_ai.modules.cooking_assistant.application.registry import (
    ConnectionRegistry,
)


async def test_registry_enforces_limits_and_releases_slots_idempotently() -> None:
    registry = ConnectionRegistry(
        max_connections=2,
        max_connections_per_principal=1,
    )

    first_slot = await registry.acquire("principal-a")
    assert first_slot is not None
    assert await registry.acquire("principal-a") is None

    second_slot = await registry.acquire("principal-b")
    assert second_slot is not None
    assert await registry.acquire("principal-c") is None
    assert registry.active_count == 2
    assert registry.active_count_for("principal-a") == 1
    assert dict(registry.active_counts_by_principal) == {
        "principal-a": 1,
        "principal-b": 1,
    }

    await first_slot.release()
    await first_slot.release()
    assert registry.active_count == 1

    replacement_slot = await registry.acquire("principal-a")
    assert replacement_slot is not None
    await replacement_slot.release()
    await second_slot.release()
    await registry.drain()

    assert registry.active_count == 0
    assert dict(registry.active_counts_by_principal) == {}


async def test_close_all_cancels_connection_tasks_and_drain_waits_for_release() -> None:
    registry = ConnectionRegistry(
        max_connections=1,
        max_connections_per_principal=1,
    )
    acquired = asyncio.Event()
    keep_open = asyncio.Event()

    async def run_connection() -> None:
        slot = await registry.acquire("principal-a")
        assert slot is not None
        acquired.set()
        try:
            await keep_open.wait()
        finally:
            await slot.release()

    connection_task = asyncio.create_task(run_connection())
    await acquired.wait()

    await registry.close_all()
    await registry.drain()

    with pytest.raises(asyncio.CancelledError):
        await connection_task
    assert registry.active_count == 0
