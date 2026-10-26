"""프로세스 안의 활성 요리비서 연결 수와 종료를 관리합니다."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from uuid import UUID, uuid4


@dataclass(frozen=True, slots=True)
class ConnectionSlot:
    """연결 하나가 소유하고 마지막에 반환하는 등록 슬롯입니다."""

    _registry: "ConnectionRegistry"
    _slot_id: UUID
    user_id: str

    async def release(self) -> None:
        """이미 반환된 슬롯도 안전하게 다시 반환할 수 있게 합니다."""

        # 동일한 슬롯을 여러 번 반환해도 무시하도록
        await self._registry._release(self._slot_id)


@dataclass(frozen=True, slots=True)
class _ConnectionRecord:
    """종료 시 연결별 수명주기 작업을 취소하기 위한 내부 기록입니다."""

    user_id: str
    """WebSocket 연결 A
        └─ Task A
        └─ ConnectionLifecycleHandler 실행
            └─ _ConnectionFlow.execute() <- owner_task (서버가 종료될 때 모든 작업을 종료하기 위함)
    """
    owner_task: asyncio.Task[object] | None


class ConnectionRegistry:
    """프로세스 및 사용자별 동시 연결 제한을 원자적으로 적용합니다."""

    def __init__(
        self,
        *,
        max_connections: int,
        max_connections_per_principal: int,
        connection_protection: Callable[[bool], Awaitable[None]] | None = None,
    ) -> None:
        self._max_connections = max_connections
        self._max_connections_per_principal = max_connections_per_principal
        self._connection_protection = connection_protection
        self._records: dict[UUID, _ConnectionRecord] = {}  # 현재 등록된 모든 연결
        self._principal_counts: Counter[str] = Counter()  # 사용자별 연결 수
        # 명세는 사용자별로 1개씩 연결이지만,
        # 일부 예외(잠깐 끊김) 으로 인해 2개 허용해야하는 상황 고려
        self._lock = asyncio.Lock()
        self._empty = asyncio.Condition(self._lock)

    @property
    def active_count(self) -> int:
        """현재 프로세스의 활성 연결 수를 반환합니다."""
        return len(self._records)

    @property
    def active_counts_by_principal(self) -> Mapping[str, int]:
        """사용자별 활성 연결 수의 읽기 전용 스냅샷을 반환합니다."""
        return MappingProxyType(dict(self._principal_counts))

    def active_count_for(self, user_id: str) -> int:
        """특정 사용자의 현재 활성 연결 수를 반환합니다."""
        return self._principal_counts[user_id]

    async def acquire(self, user_id: str) -> ConnectionSlot | None:
        """두 연결 제한을 모두 만족하면 현재 작업에 슬롯을 할당합니다."""
        async with self._lock:
            if len(self._records) >= self._max_connections:
                return None
            if self._principal_counts[user_id] >= self._max_connections_per_principal:
                return None

            # 마지막 반환·주기 갱신과 같은 잠금 안에서 보호를 확인한 뒤 수락합니다.
            # 실패 시 슬롯을 만들지 않아 보호되지 않은 음성 대화가 시작되지 않습니다.
            if not self._records and self._connection_protection is not None:
                await self._connection_protection(True)

            slot_id = uuid4()
            owner_task = asyncio.current_task()
            self._records[slot_id] = _ConnectionRecord(
                user_id=user_id,
                owner_task=owner_task,
            )
            self._principal_counts[user_id] += 1
            return ConnectionSlot(self, slot_id, user_id)  # 연결 허용 및 반환

    async def _release(self, slot_id: UUID) -> None:
        """슬롯을 한 번만 제거하고 대기 중인 종료 절차를 깨웁니다."""
        async with self._empty:
            record = self._records.pop(slot_id, None)  # 등록된 슬롯 제거
            if record is None:
                return

            self._principal_counts[record.user_id] -= 1
            if self._principal_counts[record.user_id] == 0:
                del self._principal_counts[record.user_id]
            if not self._records:
                self._empty.notify_all()

    async def refresh_protection(self) -> None:
        """활성 연결이 있으면 보호를 갱신하고 비어 있으면 축소를 허용합니다."""
        async with self._lock:
            if self._connection_protection is not None:
                await self._connection_protection(bool(self._records))

    async def close_all(self) -> None:
        """활성 연결 작업을 취소해 각 수명주기의 정리 경로를 실행합니다."""
        current_task = asyncio.current_task()
        # 연결 task 취소 -> 각 연결 session 정리 ..
        async with self._lock:
            owner_tasks = {
                record.owner_task
                for record in self._records.values()
                if record.owner_task is not None and record.owner_task is not current_task
            }

        for owner_task in owner_tasks:
            owner_task.cancel()

    async def drain(self) -> None:
        """모든 연결이 각자의 슬롯을 반환할 때까지 기다립니다."""
        async with self._empty:
            await self._empty.wait_for(lambda: not self._records)


__all__ = ["ConnectionRegistry", "ConnectionSlot"]
