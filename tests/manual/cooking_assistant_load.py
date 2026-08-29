#!/usr/bin/env -S uv run --locked --script
"""외부 dev 환경의 요리비서 WebSocket을 단계적으로 부하 테스트합니다.

이 스크립트는 pytest 대상이 아닌 수동 E2E 도구입니다. Backend 공개 API로
게스트와 요리 세션을 만든 뒤, 각 사용자마다 독립된 Access Token으로 AI 서버에
연결합니다. 토큰·사용자 ID·세션 ID·전사·오디오는 결과에 기록하지 않습니다.

입력 오디오는 선택 사항입니다. 지정한다면 헤더 없는 PCM_S16LE mono 16kHz
파일이어야 하며, 같은 합성·승인된 테스트 음원을 모든 가상 사용자가 보냅니다.
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import math
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from collections import Counter
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml  # type: ignore[import-untyped]
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

_CLIENT_AUDIO_BYTES_PER_SECOND = 16_000 * 2
_DEFAULT_MAX_UTTERANCE_BYTES = 1_048_576
_SAFE_TARGET_MARKERS = ("dev", "test", "localhost", "127.0.0.1")
_DEFAULT_CONFIG_PATH = Path(__file__).with_suffix(".yaml")


class LoadTestFailure(Exception):
    """민감한 응답 본문 없이 부하 테스트 실패 코드를 전달합니다."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class LoadConfig:
    """명령행에서 검증한 한 번의 부하 테스트 설정입니다."""

    api_base: str
    ws_url: str
    recipe_seed: str
    stages: tuple[int, ...]
    stage_hold_seconds: float
    stage_ramp_seconds: float
    provision_concurrency: int
    request_timeout_seconds: float
    ready_timeout_seconds: float
    close_timeout_seconds: float
    audio_chunk_ms: int
    audio_interval_seconds: float
    audio: tuple[bytes, ...]
    complete_sessions: bool
    output: Path | None


@dataclass(frozen=True, slots=True)
class ProvisionedSession:
    """실행 중에만 메모리에 두고 결과에는 직렬화하지 않는 인증 정보입니다."""

    access_token: str
    cooking_session_id: str
    recipe_id: int


@dataclass(slots=True)
class UserResult:
    """비밀값과 대화 내용을 제외한 가상 사용자 관측 결과입니다."""

    virtual_user: int
    provision_ms: float | None = None
    handshake_ms: float | None = None
    attached_ms: float | None = None
    ready_ms: float | None = None
    first_audio_latency_ms: float | None = None
    connected: bool = False
    ready: bool = False
    assistant_closed: bool = False
    close_code: int | None = None
    error_code: str | None = None
    binary_frames: int = 0
    binary_bytes: int = 0
    event_counts: Counter[str] = field(default_factory=Counter)


@dataclass(frozen=True, slots=True)
class StageResult:
    """각 목표 동시 연결 단계가 끝났을 때의 스냅샷입니다."""

    target_users: int
    ready_users: int
    open_users: int
    failed_users: int
    hold_seconds: float


class RecipeCatalog:
    """첫 게스트 토큰으로 레시피 목록을 한 번 읽고 사용자마다 무작위 배정합니다."""

    def __init__(self, seed: str) -> None:
        self.seed = seed
        self._recipe_ids: tuple[int, ...] | None = None
        self._lock = asyncio.Lock()

    async def choose(self, client: httpx.AsyncClient, access_token: str) -> int:
        """인증된 목록의 첫 페이지에서 레시피 ID 하나를 무작위로 반환합니다."""
        async with self._lock:
            if self._recipe_ids is None:
                response = await client.get(
                    "/api/v1/recipes",
                    params={"seed": self.seed, "page": 0, "size": 50},
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if not response.is_success:
                    raise LoadTestFailure(f"RECIPE_LIST_HTTP_{response.status_code}")
                try:
                    items = response.json()["items"]
                except (KeyError, TypeError, ValueError) as error:
                    raise LoadTestFailure("RECIPE_LIST_INVALID_RESPONSE") from error
                if not isinstance(items, list):
                    raise LoadTestFailure("RECIPE_LIST_INVALID_RESPONSE")
                recipe_ids = tuple(
                    recipe_id
                    for item in items
                    if isinstance(item, dict)
                    and (recipe_id := _parse_positive_numeric_id(item.get("id"))) is not None
                )
                if not recipe_ids:
                    raise LoadTestFailure("RECIPE_LIST_EMPTY")
                self._recipe_ids = recipe_ids
            return secrets.choice(self._recipe_ids)


def _parse_positive_numeric_id(raw_id: object) -> int | None:
    """Backend Long ID의 JSON 숫자 문자열 계약을 양의 정수로 검증합니다."""
    if isinstance(raw_id, bool):
        return None
    if isinstance(raw_id, int):
        return raw_id if raw_id > 0 else None
    if isinstance(raw_id, str) and raw_id.isascii() and raw_id.isdigit():
        parsed = int(raw_id)
        return parsed if parsed > 0 else None
    return None


class VirtualUser:
    """Access Token 하나와 WebSocket 하나의 전체 수명주기를 소유합니다."""

    def __init__(
        self,
        *,
        ordinal: int,
        session: ProvisionedSession,
        config: LoadConfig,
        result: UserResult,
    ) -> None:
        self.ordinal = ordinal
        self.session = session
        self.config = config
        self.result = result
        self.websocket: ClientConnection | None = None
        self.receiver: asyncio.Task[None] | None = None
        self.attached = asyncio.Event()
        self.ready = asyncio.Event()
        self.assistant_closed = asyncio.Event()
        self.connection_closed = asyncio.Event()
        self.send_lock = asyncio.Lock()
        self.closing_requested = False
        self.last_utterance_ended_at: float | None = None
        self.client_context: dict[str, object] = {
            "current_step_index": 0,
            "video_position_ms": 0,
            "playback_state": "PAUSED",
            "timer": None,
        }

    @property
    def is_open(self) -> bool:
        """연결이 준비됐고 아직 종료 신호를 관측하지 않았는지 반환합니다."""
        return self.result.ready and not self.connection_closed.is_set()

    async def connect(self) -> None:
        """인증 WebSocket을 열고 attach와 Provider 준비 완료까지 기다립니다."""
        started_at = time.monotonic()
        try:
            self.websocket = await connect(
                self.config.ws_url,
                additional_headers={"Authorization": f"Bearer {self.session.access_token}"},
                open_timeout=self.config.request_timeout_seconds,
                close_timeout=self.config.close_timeout_seconds,
                ping_interval=20,
                ping_timeout=20,
                max_size=_DEFAULT_MAX_UTTERANCE_BYTES,
            )
            connected_at = time.monotonic()
            self.result.connected = True
            self.result.handshake_ms = _milliseconds(connected_at - started_at)
            self.receiver = asyncio.create_task(
                self._receive_loop(),
                name=f"load-vu-{self.ordinal}-receiver",
            )
            await self._send_json(
                {
                    "type": "session.attach",
                    "payload": {
                        "cooking_session_id": self.session.cooking_session_id,
                        "client_context": self._client_context_snapshot(),
                    },
                }
            )
            async with asyncio.timeout(self.config.ready_timeout_seconds):
                await self.attached.wait()
                self.result.attached_ms = _milliseconds(time.monotonic() - connected_at)
                await self.ready.wait()
                self.result.ready_ms = _milliseconds(time.monotonic() - connected_at)
                self.result.ready = True
        except InvalidStatus as error:
            status_code = error.response.status_code
            self.result.error_code = f"HANDSHAKE_HTTP_{status_code}"
            await self._force_close()
        except TimeoutError:
            self.result.error_code = "READY_TIMEOUT"
            await self._force_close()
        except Exception as error:
            self.result.error_code = _safe_exception_code("CONNECT", error)
            await self._force_close()

    async def send_utterance(self, audio: bytes) -> None:
        """한 발화 경계 안에서 PCM을 실제 재생 속도에 맞춰 전송합니다."""
        if not self.is_open:
            return
        await self._send_json(
            {
                "type": "input_audio.started",
                "payload": {"client_context": self._client_context_snapshot()},
            }
        )
        chunk_bytes = _CLIENT_AUDIO_BYTES_PER_SECOND * self.config.audio_chunk_ms // 1_000
        for offset in range(0, len(audio), chunk_bytes):
            chunk = audio[offset : offset + chunk_bytes]
            await self._send_binary(chunk)
            await asyncio.sleep(len(chunk) / _CLIENT_AUDIO_BYTES_PER_SECOND)
        await self._send_json({"type": "input_audio.ended", "payload": {}})
        self.last_utterance_ended_at = time.monotonic()

    async def close(self) -> None:
        """공개 정상 종료 이벤트를 보내고 소켓과 수신 작업을 회수합니다."""
        websocket = self.websocket
        if websocket is None:
            return
        self.closing_requested = True
        if not self.connection_closed.is_set():
            try:
                await self._send_json(
                    {"type": "assistant.close", "payload": {"reason": "user_closed"}}
                )
                async with asyncio.timeout(self.config.close_timeout_seconds):
                    await self.assistant_closed.wait()
            except (ConnectionClosed, TimeoutError):
                pass
        await self._force_close()

    async def _receive_loop(self) -> None:
        websocket = self.websocket
        assert websocket is not None
        try:
            async for frame in websocket:
                if isinstance(frame, bytes):
                    self.result.binary_frames += 1
                    self.result.binary_bytes += len(frame)
                    if (
                        self.result.first_audio_latency_ms is None
                        and self.last_utterance_ended_at is not None
                    ):
                        self.result.first_audio_latency_ms = _milliseconds(
                            time.monotonic() - self.last_utterance_ended_at
                        )
                    continue
                await self._handle_text_frame(frame)
        except ConnectionClosed as error:
            self.result.close_code = error.code
            if not self.closing_requested and self.result.error_code is None and error.code != 1000:
                self.result.error_code = f"UNEXPECTED_CLOSE_{error.code}"
        except Exception as error:
            if self.result.error_code is None:
                self.result.error_code = _safe_exception_code("RECEIVE", error)
        finally:
            if self.result.close_code is None:
                self.result.close_code = websocket.close_code
            self.connection_closed.set()

    async def _handle_text_frame(self, raw_frame: str) -> None:
        try:
            event = json.loads(raw_frame)
        except json.JSONDecodeError:
            self.result.error_code = "INVALID_SERVER_JSON"
            return
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            self.result.error_code = "INVALID_SERVER_EVENT"
            return

        event_type = event["type"]
        self.result.event_counts[event_type] += 1
        if event_type == "session.attached":
            self.attached.set()
        elif event_type == "assistant.ready":
            self.ready.set()
        elif event_type == "assistant.closed":
            self.result.assistant_closed = True
            self.assistant_closed.set()
        elif event_type == "tool.call":
            await self._handle_tool_call(event)

    async def _handle_tool_call(self, event: dict[str, Any]) -> None:
        """부하 실행이 모델의 동기 도구 대기에서 멈추지 않게 성공 read-back을 보냅니다."""
        payload = event.get("payload")
        if not isinstance(payload, dict):
            self.result.error_code = "INVALID_TOOL_CALL"
            return
        command_id = payload.get("command_id")
        name = payload.get("name")
        arguments = payload.get("arguments")
        if not isinstance(command_id, str) or not isinstance(name, str):
            self.result.error_code = "INVALID_TOOL_CALL"
            return
        if not isinstance(arguments, dict):
            arguments = {}

        self._apply_tool_result(name, arguments)
        await self._send_json(
            {
                "type": "tool.result",
                "payload": {
                    "command_id": command_id,
                    "result": {"status": "SUCCEEDED", "error_code": None},
                    "client_context": self._client_context_snapshot(),
                },
            }
        )

    def _apply_tool_result(self, name: str, arguments: dict[str, Any]) -> None:
        """성공한 테스트 명령의 최소 클라이언트 상태를 read-back에 반영합니다."""
        if name == "player.play":
            self.client_context["playback_state"] = "PLAYING"
        elif name == "player.pause":
            self.client_context["playback_state"] = "PAUSED"
        elif name == "player.seek" and isinstance(arguments.get("position_ms"), int):
            self.client_context["video_position_ms"] = arguments["position_ms"]
        elif name == "cooking.step.go_to" and isinstance(arguments.get("step_index"), int):
            self.client_context["current_step_index"] = arguments["step_index"]
        elif name == "timer.start" and isinstance(arguments.get("duration_ms"), int):
            self.client_context["timer"] = {
                "state": "RUNNING",
                "remaining_ms": arguments["duration_ms"],
            }
        elif name == "timer.pause":
            timer = self.client_context.get("timer")
            if isinstance(timer, dict):
                timer["state"] = "PAUSED"
        elif name == "timer.resume":
            timer = self.client_context.get("timer")
            if isinstance(timer, dict):
                timer["state"] = "RUNNING"
        elif name == "timer.cancel":
            self.client_context["timer"] = None

    def _client_context_snapshot(self) -> dict[str, object]:
        """다른 비동기 동작이 바꾸지 못하는 현재 상태 사본을 반환합니다."""
        timer = self.client_context["timer"]
        return {
            "current_step_index": self.client_context["current_step_index"],
            "video_position_ms": self.client_context["video_position_ms"],
            "playback_state": self.client_context["playback_state"],
            "timer": dict(timer) if isinstance(timer, dict) else None,
        }

    async def _send_json(self, event: dict[str, object]) -> None:
        websocket = self.websocket
        if websocket is None:
            raise LoadTestFailure("WEBSOCKET_NOT_CONNECTED")
        encoded = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        async with self.send_lock:
            await websocket.send(encoded)

    async def _send_binary(self, chunk: bytes) -> None:
        websocket = self.websocket
        if websocket is None:
            raise LoadTestFailure("WEBSOCKET_NOT_CONNECTED")
        async with self.send_lock:
            await websocket.send(chunk)

    async def _force_close(self) -> None:
        websocket = self.websocket
        if websocket is not None:
            with suppress(Exception):
                await websocket.close()
            if self.result.close_code is None:
                self.result.close_code = websocket.close_code
        receiver = self.receiver
        if receiver is not None and receiver is not asyncio.current_task():
            if not receiver.done():
                receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
        self.connection_closed.set()


async def _provision_session(
    *,
    client: httpx.AsyncClient,
    recipe_catalog: RecipeCatalog,
    semaphore: asyncio.Semaphore,
    result: UserResult,
) -> ProvisionedSession:
    """Backend 공개 계약으로 게스트와 소유권이 있는 요리 세션을 만듭니다."""
    started_at = time.monotonic()
    async with semaphore:
        guest_response = await client.post(
            "/api/v1/auth/guest",
            json={
                "tosAgreed": True,
                "privacyAcknowledged": True,
                "analyticsAgreed": False,
            },
        )
        if not guest_response.is_success:
            raise LoadTestFailure(f"GUEST_ISSUE_HTTP_{guest_response.status_code}")
        try:
            access_token = guest_response.json()["accessToken"]
        except (KeyError, TypeError, ValueError) as error:
            raise LoadTestFailure("GUEST_ISSUE_INVALID_RESPONSE") from error
        if not isinstance(access_token, str) or not access_token:
            raise LoadTestFailure("GUEST_ISSUE_INVALID_RESPONSE")

        recipe_id = await recipe_catalog.choose(client, access_token)
        session_response = await client.post(
            "/api/v1/cooking-sessions",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"recipeId": recipe_id},
        )
        if not session_response.is_success:
            raise LoadTestFailure(f"SESSION_START_HTTP_{session_response.status_code}")
        try:
            raw_cooking_session_id = session_response.json()["id"]
        except (KeyError, TypeError, ValueError) as error:
            raise LoadTestFailure("SESSION_START_INVALID_RESPONSE") from error
        cooking_session_id = _parse_positive_numeric_id(raw_cooking_session_id)
        if cooking_session_id is None:
            raise LoadTestFailure("SESSION_START_INVALID_RESPONSE")

    result.provision_ms = _milliseconds(time.monotonic() - started_at)
    return ProvisionedSession(
        access_token=access_token,
        cooking_session_id=str(cooking_session_id),
        recipe_id=recipe_id,
    )


async def _complete_session(
    client: httpx.AsyncClient,
    session: ProvisionedSession,
    semaphore: asyncio.Semaphore,
) -> str | None:
    """테스트가 만든 제품 세션을 완료 상태로 바꾸고 사용자 데이터는 건드리지 않습니다."""
    async with semaphore:
        response = await client.post(
            f"/api/v1/cooking-sessions/{session.cooking_session_id}/complete",
            headers={"Authorization": f"Bearer {session.access_token}"},
        )
    if response.is_success:
        return None
    return f"SESSION_COMPLETE_HTTP_{response.status_code}"


async def _connect_stage(users: list[VirtualUser], ramp_seconds: float) -> None:
    """새 가상 사용자의 연결 시작을 ramp 구간에 균등하게 분산합니다."""
    if not users:
        return

    async def connect_after_delay(user: VirtualUser, delay: float) -> None:
        await asyncio.sleep(delay)
        await user.connect()

    denominator = max(len(users) - 1, 1)
    await asyncio.gather(
        *(
            connect_after_delay(user, ramp_seconds * index / denominator)
            for index, user in enumerate(users)
        )
    )


async def _hold_stage(
    *,
    users: list[VirtualUser],
    config: LoadConfig,
    stage_index: int,
    run_id: str,
) -> None:
    """단계 유지 중 설정된 간격으로 열린 사용자에게 테스트 음성을 보냅니다."""
    deadline = time.monotonic() + config.stage_hold_seconds
    utterance_round = 1
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        interval = config.audio_interval_seconds
        await asyncio.sleep(remaining if interval <= 0 else min(interval, remaining))
        if interval <= 0 or time.monotonic() >= deadline:
            continue
        open_users = [user for user in users if user.is_open]
        if not config.audio or not open_users:
            continue
        print(
            f"[{run_id}] 유지 중 {utterance_round}회차 음성을 {len(open_users)}명에게 전송합니다.",
            flush=True,
        )
        outcomes = await asyncio.gather(
            *(
                user.send_utterance(
                    config.audio[
                        (user.ordinal + stage_index + utterance_round - 1) % len(config.audio)
                    ]
                )
                for user in open_users
            ),
            return_exceptions=True,
        )
        for user, outcome in zip(open_users, outcomes, strict=True):
            if isinstance(outcome, Exception) and user.result.error_code is None:
                user.result.error_code = _safe_exception_code("AUDIO_SEND", outcome)
        utterance_round += 1


async def _run_load(config: LoadConfig) -> tuple[dict[str, object], int]:
    """사용자 준비, 단계별 연결, 선택 음성, 종료와 세션 완료를 한 번 수행합니다."""
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    started_at = datetime.now(UTC)
    maximum_users = max(config.stages)
    user_results = [UserResult(virtual_user=index + 1) for index in range(maximum_users)]
    sessions: list[ProvisionedSession] = []
    users: list[VirtualUser] = []
    stage_results: list[StageResult] = []
    completion_errors: list[str] = []
    exit_code = 0
    interrupted = False
    abort_reason: str | None = None

    timeout = httpx.Timeout(config.request_timeout_seconds)
    async with httpx.AsyncClient(
        base_url=config.api_base,
        timeout=timeout,
        follow_redirects=False,
    ) as client:
        provision_semaphore = asyncio.Semaphore(config.provision_concurrency)
        recipe_catalog = RecipeCatalog(config.recipe_seed)

        async def provision(index: int) -> ProvisionedSession | LoadTestFailure:
            try:
                return await _provision_session(
                    client=client,
                    recipe_catalog=recipe_catalog,
                    semaphore=provision_semaphore,
                    result=user_results[index],
                )
            except LoadTestFailure as error:
                user_results[index].error_code = error.code
                return error
            except Exception as error:
                code = _safe_exception_code("PROVISION", error)
                user_results[index].error_code = code
                return LoadTestFailure(code)

        try:
            connected_target = 0
            for stage_index, target in enumerate(config.stages):
                new_indexes = range(connected_target, target)
                print(
                    f"[{run_id}] Backend에 새 가상 사용자 "
                    f"{target - connected_target}명 준비를 시작합니다.",
                    flush=True,
                )
                provisioned = await asyncio.gather(*(provision(index) for index in new_indexes))
                new_sessions = [
                    item for item in provisioned if isinstance(item, ProvisionedSession)
                ]
                sessions.extend(new_sessions)
                if any(isinstance(item, LoadTestFailure) for item in provisioned):
                    exit_code = 2
                    break

                new_users = [
                    VirtualUser(
                        ordinal=index + 1,
                        session=session,
                        config=config,
                        result=user_results[index],
                    )
                    for index, session in zip(new_indexes, new_sessions, strict=True)
                ]
                users.extend(new_users)
                print(f"[{run_id}] 동시 연결 목표를 {target}명으로 올립니다.", flush=True)
                await _connect_stage(new_users, config.stage_ramp_seconds)
                connected_target = target

                open_users = [user for user in users[:target] if user.is_open]
                if len(open_users) != target:
                    stage_result = StageResult(
                        target_users=target,
                        ready_users=sum(result.ready for result in user_results[:target]),
                        open_users=len(open_users),
                        failed_users=sum(
                            result.error_code is not None for result in user_results[:target]
                        ),
                        hold_seconds=0,
                    )
                    stage_results.append(stage_result)
                    abort_reason = "TARGET_CONNECTION_LOSS_BEFORE_AUDIO"
                    exit_code = 1
                    print(
                        f"[{run_id}] target={target} open={len(open_users)}라 단계를 중단합니다.",
                        flush=True,
                    )
                    break
                if config.audio:
                    print(
                        f"[{run_id}] 준비된 {len(open_users)}명에게 테스트 음성을 전송합니다.",
                        flush=True,
                    )
                    utterance_results = await asyncio.gather(
                        *(
                            user.send_utterance(
                                config.audio[(user.ordinal + stage_index - 1) % len(config.audio)]
                            )
                            for user in open_users
                        ),
                        return_exceptions=True,
                    )
                    for user, outcome in zip(open_users, utterance_results, strict=True):
                        if isinstance(outcome, Exception) and user.result.error_code is None:
                            user.result.error_code = _safe_exception_code("AUDIO_SEND", outcome)

                await _hold_stage(
                    users=users[:target],
                    config=config,
                    stage_index=stage_index,
                    run_id=run_id,
                )
                current_results = user_results[:target]
                stage_result = StageResult(
                    target_users=target,
                    ready_users=sum(result.ready for result in current_results),
                    open_users=sum(user.is_open for user in users[:target]),
                    failed_users=sum(result.error_code is not None for result in current_results),
                    hold_seconds=config.stage_hold_seconds,
                )
                stage_results.append(stage_result)
                print(
                    f"[{run_id}] target={target} ready={stage_result.ready_users} "
                    f"open={stage_result.open_users} failed={stage_result.failed_users}",
                    flush=True,
                )
                if stage_result.open_users != target or stage_result.failed_users:
                    abort_reason = "TARGET_CONNECTION_LOSS_DURING_HOLD"
                    exit_code = 1
                    break
        except asyncio.CancelledError:
            interrupted = True
            abort_reason = "INTERRUPTED_BY_OPERATOR"
            exit_code = 130
        finally:
            if users:
                print(f"[{run_id}] 열린 WebSocket을 정상 종료합니다.", flush=True)
                await asyncio.gather(*(user.close() for user in users), return_exceptions=True)

            if config.complete_sessions and sessions:
                print(f"[{run_id}] 생성한 요리 세션을 완료 처리합니다.", flush=True)
                completion_semaphore = asyncio.Semaphore(config.provision_concurrency)
                completed = await asyncio.gather(
                    *(
                        _complete_session(client, session, completion_semaphore)
                        for session in sessions
                    )
                )
                completion_errors = [error for error in completed if error is not None]

    if any(result.error_code is not None for result in user_results):
        exit_code = max(exit_code, 1)
    if completion_errors:
        exit_code = max(exit_code, 1)

    finished_at = datetime.now(UTC)
    report: dict[str, object] = {
        "run_id": run_id,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_seconds": round((finished_at - started_at).total_seconds(), 3),
        "target": {
            "api_origin": _origin(config.api_base),
            "websocket_origin": _origin(config.ws_url),
            "recipe_selection": "random_from_authenticated_first_page",
            "recipe_seed": config.recipe_seed,
            "recipe_ids_used": dict(
                sorted(Counter(str(session.recipe_id) for session in sessions).items())
            ),
        },
        "scenario": {
            "stages": list(config.stages),
            "stage_hold_seconds": config.stage_hold_seconds,
            "stage_ramp_seconds": config.stage_ramp_seconds,
            "audio_enabled": bool(config.audio),
            "audio_samples": len(config.audio),
            "audio_bytes": sum(len(audio) for audio in config.audio),
            "audio_chunk_ms": config.audio_chunk_ms,
            "audio_interval_seconds": config.audio_interval_seconds,
            "complete_sessions": config.complete_sessions,
            "interrupted": interrupted,
            "abort_reason": abort_reason,
        },
        "stages": [asdict(result) for result in stage_results],
        "summary": _build_summary(user_results, completion_errors),
        "users": [_serialize_user_result(result) for result in user_results],
    }
    return report, exit_code


def _serialize_user_result(result: UserResult) -> dict[str, object]:
    serialized = asdict(result)
    serialized["event_counts"] = dict(sorted(result.event_counts.items()))
    return serialized


def _build_summary(results: list[UserResult], completion_errors: list[str]) -> dict[str, object]:
    error_counts = Counter(result.error_code for result in results if result.error_code is not None)
    close_codes = Counter(
        str(result.close_code) for result in results if result.close_code is not None
    )
    return {
        "requested_users": len(results),
        "provisioned_users": sum(result.provision_ms is not None for result in results),
        "connected_users": sum(result.connected for result in results),
        "ready_users": sum(result.ready for result in results),
        "cleanly_closed_users": sum(result.assistant_closed for result in results),
        "failed_users": sum(result.error_code is not None for result in results),
        "error_counts": dict(sorted(error_counts.items())),
        "close_codes": dict(sorted(close_codes.items())),
        "session_completion_errors": dict(sorted(Counter(completion_errors).items())),
        "latency_ms": {
            "provision": _latency_summary(result.provision_ms for result in results),
            "handshake": _latency_summary(result.handshake_ms for result in results),
            "attached": _latency_summary(result.attached_ms for result in results),
            "ready": _latency_summary(result.ready_ms for result in results),
            "first_audio": _latency_summary(result.first_audio_latency_ms for result in results),
        },
        "received_binary_frames": sum(result.binary_frames for result in results),
        "received_binary_bytes": sum(result.binary_bytes for result in results),
    }


def _latency_summary(values: Iterable[float | None]) -> dict[str, float] | None:
    samples = sorted(float(value) for value in values if value is not None)
    if not samples:
        return None
    return {
        "min": round(samples[0], 3),
        "p50": _percentile(samples, 50),
        "p95": _percentile(samples, 95),
        "p99": _percentile(samples, 99),
        "max": round(samples[-1], 3),
    }


def _percentile(sorted_values: list[float], percentile: int) -> float:
    index = max(0, math.ceil(percentile / 100 * len(sorted_values)) - 1)
    return round(sorted_values[index], 3)


def _milliseconds(seconds: float) -> float:
    return round(seconds * 1_000, 3)


def _safe_exception_code(prefix: str, error: Exception) -> str:
    """예외 문자열 대신 타입명만 남겨 URL·헤더·응답 본문 노출을 막습니다."""
    return f"{prefix}_{type(error).__name__.upper()}"


def _origin(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _validate_stages(raw_stages: object) -> tuple[int, ...]:
    if not isinstance(raw_stages, list) or not raw_stages:
        raise LoadTestFailure("CONFIG_STAGES_MUST_BE_NON_EMPTY_LIST")
    if any(isinstance(stage, bool) or not isinstance(stage, int) for stage in raw_stages):
        raise LoadTestFailure("CONFIG_STAGES_MUST_BE_INTEGERS")
    stages = tuple(raw_stages)
    if any(stage < 1 for stage in stages):
        raise LoadTestFailure("CONFIG_STAGES_MUST_BE_POSITIVE")
    if any(current >= following for current, following in pairwise(stages)):
        raise LoadTestFailure("CONFIG_STAGES_MUST_BE_STRICTLY_ASCENDING")
    return stages


def _required_string(document: dict[str, object], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise LoadTestFailure(f"CONFIG_{key.upper()}_MUST_BE_NON_EMPTY_STRING")
    return value.strip()


def _required_positive_int(document: dict[str, object], key: str) -> int:
    value = document.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise LoadTestFailure(f"CONFIG_{key.upper()}_MUST_BE_POSITIVE_INTEGER")
    return value


def _required_positive_float(document: dict[str, object], key: str) -> float:
    value = document.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise LoadTestFailure(f"CONFIG_{key.upper()}_MUST_BE_POSITIVE_NUMBER")
    return float(value)


def _required_non_negative_float(document: dict[str, object], key: str) -> float:
    value = document.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise LoadTestFailure(f"CONFIG_{key.upper()}_MUST_BE_NON_NEGATIVE_NUMBER")
    return float(value)


def _required_boolean(document: dict[str, object], key: str) -> bool:
    value = document.get(key)
    if not isinstance(value, bool):
        raise LoadTestFailure(f"CONFIG_{key.upper()}_MUST_BE_BOOLEAN")
    return value


def _validate_target_url(raw_url: str, allowed_schemes: frozenset[str], name: str) -> None:
    parsed = urlparse(raw_url)
    if parsed.scheme not in allowed_schemes or not parsed.hostname:
        schemes = ", ".join(sorted(allowed_schemes))
        raise LoadTestFailure(f"CONFIG_{name.upper()}_MUST_USE_{schemes.upper()}")


def _is_safe_non_production_target(raw_url: str) -> bool:
    hostname = (urlparse(raw_url).hostname or "").lower()
    return any(marker in hostname for marker in _SAFE_TARGET_MARKERS)


def _read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as audio_file:
        if (
            audio_file.getnchannels() != 1
            or audio_file.getsampwidth() != 2
            or audio_file.getframerate() != 16_000
        ):
            raise LoadTestFailure("AUDIO_WAV_MUST_BE_PCM_S16LE_MONO_16KHZ")
        return audio_file.readframes(audio_file.getnframes())


def _decode_audio(path: Path) -> bytes:
    suffix = path.suffix.lower()
    if suffix == ".pcm":
        return path.read_bytes()
    if suffix == ".wav":
        return _read_wav(path)
    if suffix != ".m4a":
        raise LoadTestFailure("AUDIO_FORMAT_MUST_BE_M4A_WAV_OR_PCM")

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is not None:
        converted = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                str(path),
                "-f",
                "s16le",
                "-acodec",
                "pcm_s16le",
                "-ac",
                "1",
                "-ar",
                "16000",
                "pipe:1",
            ],
            check=False,
            capture_output=True,
        )
        if converted.returncode != 0:
            raise LoadTestFailure("AUDIO_FFMPEG_CONVERSION_FAILED")
        return converted.stdout

    afconvert = shutil.which("afconvert")
    if afconvert is None:
        raise LoadTestFailure("AUDIO_CONVERTER_NOT_FOUND")
    with tempfile.TemporaryDirectory(prefix="naembii-load-audio-") as temporary_directory:
        output = Path(temporary_directory) / "converted.wav"
        converted = subprocess.run(
            [
                afconvert,
                "-f",
                "WAVE",
                "-d",
                "LEI16@16000",
                "-c",
                "1",
                str(path),
                str(output),
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if converted.returncode != 0:
            raise LoadTestFailure("AUDIO_AFCONVERT_CONVERSION_FAILED")
        return _read_wav(output)


def _load_audio_samples(
    config_directory: Path, pattern: str, maximum_bytes: int
) -> tuple[bytes, ...]:
    expanded_pattern = str((config_directory / pattern).resolve())
    paths = tuple(Path(path) for path in sorted(glob.glob(expanded_pattern)))
    samples: list[bytes] = []
    for path in paths:
        audio = _decode_audio(path)
        if not audio:
            raise LoadTestFailure("AUDIO_SAMPLE_MUST_NOT_BE_EMPTY")
        if len(audio) > maximum_bytes:
            raise LoadTestFailure("AUDIO_SAMPLE_EXCEEDS_MAX_AUDIO_BYTES")
        if len(audio) % 2 != 0:
            raise LoadTestFailure("AUDIO_SAMPLE_MUST_HAVE_COMPLETE_S16LE_FRAMES")
        samples.append(audio)
    return tuple(samples)


def _load_document(config_path: Path) -> dict[str, object]:
    try:
        raw_document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise LoadTestFailure("CONFIG_FILE_READ_FAILED") from error
    except yaml.YAMLError as error:
        raise LoadTestFailure("CONFIG_YAML_INVALID") from error
    if not isinstance(raw_document, dict) or any(not isinstance(key, str) for key in raw_document):
        raise LoadTestFailure("CONFIG_ROOT_MUST_BE_MAPPING")
    return raw_document


def _config_from_file(config_path: Path) -> LoadConfig:
    document = _load_document(config_path)
    allowed_keys = {
        "api_base",
        "ws_url",
        "recipe_seed",
        "stages",
        "stage_hold_seconds",
        "stage_ramp_seconds",
        "provision_concurrency",
        "request_timeout_seconds",
        "ready_timeout_seconds",
        "close_timeout_seconds",
        "audio_glob",
        "audio_chunk_ms",
        "audio_interval_seconds",
        "max_audio_bytes",
        "complete_sessions",
        "output",
        "confirm_dev_data_writes",
        "allow_non_dev_target",
    }
    extra_keys = set(document) - allowed_keys
    if extra_keys:
        raise LoadTestFailure(f"CONFIG_UNKNOWN_KEYS_{'_'.join(sorted(extra_keys)).upper()}")

    api_base = _required_string(document, "api_base").rstrip("/")
    ws_url = _required_string(document, "ws_url")
    recipe_seed = _required_string(document, "recipe_seed")
    if len(recipe_seed) > 64:
        raise LoadTestFailure("CONFIG_RECIPE_SEED_MUST_BE_AT_MOST_64_CHARACTERS")
    stages = _validate_stages(document.get("stages"))
    stage_hold_seconds = _required_positive_float(document, "stage_hold_seconds")
    stage_ramp_seconds = _required_non_negative_float(document, "stage_ramp_seconds")
    provision_concurrency = _required_positive_int(document, "provision_concurrency")
    request_timeout_seconds = _required_positive_float(document, "request_timeout_seconds")
    ready_timeout_seconds = _required_positive_float(document, "ready_timeout_seconds")
    close_timeout_seconds = _required_positive_float(document, "close_timeout_seconds")
    audio_chunk_ms = _required_positive_int(document, "audio_chunk_ms")
    if not 20 <= audio_chunk_ms <= 100:
        raise LoadTestFailure("CONFIG_AUDIO_CHUNK_MS_MUST_BE_BETWEEN_20_AND_100")
    audio_interval_seconds = _required_non_negative_float(document, "audio_interval_seconds")
    max_audio_bytes = _required_positive_int(document, "max_audio_bytes")
    complete_sessions = _required_boolean(document, "complete_sessions")
    confirm_dev_data_writes = _required_boolean(document, "confirm_dev_data_writes")
    allow_non_dev_target = _required_boolean(document, "allow_non_dev_target")
    if not confirm_dev_data_writes:
        raise LoadTestFailure("CONFIG_MUST_CONFIRM_DEV_DATA_WRITES")
    _validate_target_url(api_base, frozenset({"http", "https"}), "api_base")
    _validate_target_url(ws_url, frozenset({"ws", "wss"}), "ws_url")
    if not allow_non_dev_target and not all(
        _is_safe_non_production_target(url) for url in (api_base, ws_url)
    ):
        raise LoadTestFailure("CONFIG_NON_DEV_TARGET_REQUIRES_EXPLICIT_ALLOW")

    audio_glob = _required_string(document, "audio_glob")
    audio = _load_audio_samples(config_path.parent, audio_glob, max_audio_bytes)
    output_value = document.get("output")
    if output_value is not None and not isinstance(output_value, str):
        raise LoadTestFailure("CONFIG_OUTPUT_MUST_BE_STRING_OR_NULL")
    output = None if output_value is None else Path(output_value).expanduser()
    return LoadConfig(
        api_base=api_base,
        ws_url=ws_url,
        recipe_seed=recipe_seed,
        stages=stages,
        stage_hold_seconds=stage_hold_seconds,
        stage_ramp_seconds=stage_ramp_seconds,
        provision_concurrency=provision_concurrency,
        request_timeout_seconds=request_timeout_seconds,
        ready_timeout_seconds=ready_timeout_seconds,
        close_timeout_seconds=close_timeout_seconds,
        audio_chunk_ms=audio_chunk_ms,
        audio_interval_seconds=audio_interval_seconds,
        audio=audio,
        complete_sessions=complete_sessions,
        output=output,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "YAML 설정으로 Backend 게스트·요리 세션을 준비하고 외부 요리비서 WSS를 "
            "단계 부하 테스트합니다."
        )
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=_DEFAULT_CONFIG_PATH,
        help=f"기본값: {_DEFAULT_CONFIG_PATH}",
    )
    return parser


def main() -> int:
    parser = _build_parser()
    arguments = parser.parse_args()
    try:
        config = _config_from_file(arguments.config.resolve())
    except LoadTestFailure as error:
        parser.error(error.code)

    report, exit_code = asyncio.run(_run_load(config))
    summary = report["summary"]
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True), flush=True)
    if config.output is not None:
        config.output.parent.mkdir(parents=True, exist_ok=True)
        config.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"결과 저장: {config.output}", flush=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
