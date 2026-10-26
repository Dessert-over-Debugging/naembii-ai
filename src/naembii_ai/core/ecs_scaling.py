"""ECS 종료 보호와 연결 수 지표를 배포 어댑터에 격리합니다."""

import json
import sys
import time
from collections.abc import Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError


class _ProtectionState(BaseModel):
    """에이전트의 보호 확인 응답에서 신뢰할 필드만 검증합니다."""

    model_config = ConfigDict(extra="ignore")
    enabled: StrictBool = Field(alias="ProtectionEnabled")


class _ProtectionResponse(BaseModel):
    """HTTP 성공에도 보호 확인 필드가 없으면 거부합니다."""

    model_config = ConfigDict(extra="ignore")
    protection: _ProtectionState


class _ProtectionRequest(BaseModel):
    """보호 요청도 전송 경계에서 타입과 유효 기간을 검증합니다."""

    enabled: StrictBool = Field(alias="ProtectionEnabled")
    expires_in_minutes: int | None = Field(default=None, alias="ExpiresInMinutes", ge=1, le=2880)


class EcsTaskProtection:
    """연결을 수락하기 전에 태스크의 자동 축소 보호를 확인합니다."""

    def __init__(self, client: httpx.AsyncClient, *, expires_in_minutes: int) -> None:
        self._client = client
        self._expires_in_minutes = expires_in_minutes

    async def __call__(self, enabled: bool) -> None:
        payload = _ProtectionRequest(
            ProtectionEnabled=enabled,
            ExpiresInMinutes=self._expires_in_minutes if enabled else None,
        )
        response = await self._client.put(
            "task-protection/v1/state", json=payload.model_dump(by_alias=True, exclude_none=True)
        )
        response.raise_for_status()
        body = response.json()
        # 에이전트는 HTTP 200에도 failure/error를 실을 수 있습니다.
        if isinstance(body, dict) and ("failure" in body or "error" in body):
            raise RuntimeError("ECS task protection was not confirmed")
        try:
            protection = _ProtectionResponse.model_validate(body).protection
        except ValidationError:
            raise RuntimeError("ECS task protection was not confirmed") from None
        if protection.enabled is not enabled:
            raise RuntimeError("ECS task protection was not confirmed")

    async def aclose(self) -> None:
        await self._client.aclose()


class ConnectionMetrics:
    """안전한 연결 수만 EMF로 내보내며 사용자·태스크별 시계열을 만들지 않습니다."""

    def __init__(
        self,
        *,
        namespace: str,
        cluster_name: str,
        service_name: str,
        write: Callable[[str], object] = sys.stdout.write,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._namespace = namespace
        self._cluster_name = cluster_name
        self._service_name = service_name
        self._write = write
        self._clock = clock

    def __call__(self, active_count: int) -> None:
        self._write(
            json.dumps(
                {
                    "_aws": {
                        "Timestamp": int(self._clock() * 1000),
                        "CloudWatchMetrics": [
                            {
                                "Namespace": self._namespace,
                                "Dimensions": [["ClusterName", "ServiceName"]],
                                "Metrics": [{"Name": "ActiveConnections", "Unit": "Count"}],
                            }
                        ],
                    },
                    "ClusterName": self._cluster_name,
                    "ServiceName": self._service_name,
                    "ActiveConnections": active_count,
                },
                separators=(",", ":"),
            )
            + "\n"
        )
