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


async def test_first_connection_is_registered_only_after_protection_confirmation() -> None:
    called = asyncio.Event()
    confirmed = asyncio.Event()
    states: list[bool] = []

    async def protect(enabled: bool) -> None:
        states.append(enabled)
        if enabled:
            called.set()
            await confirmed.wait()

    registry = ConnectionRegistry(
        max_connections=2, max_connections_per_principal=1, connection_protection=protect
    )
    pending = asyncio.create_task(registry.acquire("a"))
    await called.wait()
    assert registry.active_count == 0
    confirmed.set()
    slot = await pending
    assert slot is not None
    await registry.refresh_protection()
    assert states == [True, True]
    await slot.release()
    await registry.refresh_protection()
    assert states == [True, True, False]


async def test_failed_protection_does_not_leak_capacity() -> None:
    async def protect(enabled: bool) -> None:
        if enabled:
            raise RuntimeError("protection unavailable")

    registry = ConnectionRegistry(
        max_connections=1, max_connections_per_principal=1, connection_protection=protect
    )
    with pytest.raises(RuntimeError, match="protection unavailable"):
        await registry.acquire("a")
    assert registry.active_count == 0
    assert dict(registry.active_counts_by_principal) == {}
    await registry.refresh_protection()


async def test_new_connection_waits_for_idle_unprotection_then_reprotects() -> None:
    releasing_protection = asyncio.Event()
    finish_release = asyncio.Event()
    states: list[bool] = []

    async def protect(enabled: bool) -> None:
        states.append(enabled)
        if not enabled:
            releasing_protection.set()
            await finish_release.wait()

    registry = ConnectionRegistry(
        max_connections=1, max_connections_per_principal=1, connection_protection=protect
    )
    release_task = asyncio.create_task(registry.refresh_protection())
    await releasing_protection.wait()
    pending = asyncio.create_task(registry.acquire("a"))
    assert registry.active_count == 0
    finish_release.set()
    await release_task
    slot = await pending
    assert slot is not None
    assert states == [False, True]
    await slot.release()


async def test_cancelled_protection_does_not_register_a_slot() -> None:
    entered = asyncio.Event()
    wait = asyncio.Event()

    async def protect(enabled: bool) -> None:
        if enabled:
            entered.set()
            await wait.wait()

    registry = ConnectionRegistry(
        max_connections=1, max_connections_per_principal=1, connection_protection=protect
    )
    pending = asyncio.create_task(registry.acquire("a"))
    await entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert registry.active_count == 0
    await registry.refresh_protection()
