"""Langfuse 클라이언트의 수명주기와 가명 식별자 생성을 담당합니다.

여기에는 SDK를 열고 닫는 일과, 제품 식별자를 그대로 외부로 보내지 않기 위한
가명화만 둡니다. 무엇을 어떤 계층으로 기록할지는 그 기능을 소유한 모듈이
정합니다.

Langfuse가 꺼져 있거나 초기화에 실패해도 서비스는 그대로 동작해야 하므로,
이 모듈은 실패를 밖으로 던지지 않고 `None`을 돌려줍니다. 반대로 켜 두고
필요한 설정을 빠뜨린 배포는 외부 장애가 아니라 잘못된 설정이라, 설정 검증
단계(`LangfuseSettings`)에서 기동을 막습니다.
"""

import asyncio
import base64
import hashlib
import hmac
import logging
from typing import TYPE_CHECKING, Self

from naembii_ai.config import AppEnvironment, LangfuseSettings
from naembii_ai.core.logging import get_logger, log_event

if TYPE_CHECKING:
    from langfuse import Langfuse

logger = get_logger(__name__)

# Langfuse 초기화 실패
_LANGFUSE_INIT_FAILED = "LANGFUSE_INIT_FAILED"
# 종료 시 남은 추적을 내보내지 못함
_LANGFUSE_SHUTDOWN_FAILED = "LANGFUSE_SHUTDOWN_FAILED"

# base64url 인코딩 뒤 남기는 길이입니다. 128비트 이상을 보존합니다.
_PSEUDONYM_CHARS = 24


def pseudonymize(value: str, *, key: bytes, environment: AppEnvironment) -> str:
    """제품 식별자를 되돌리기 어려운 안정적인 가명으로 바꿉니다.

    같은 입력은 프로세스와 재접속을 넘어 같은 값이 되므로 한 세션으로 묶이고,
    키를 모르면 원본을 되찾기 어렵습니다. 환경을 함께 넣어 개발과 운영의
    같은 식별자가 같은 가명이 되지 않게 합니다.

    단순 해시가 아니라 HMAC인 이유는, 입력 공간이 좁거나 알려진 값이면
    해시는 그대로 되짚을 수 있기 때문입니다.

    키를 교체하면 같은 세션이 다른 값으로 갈라지지만, 키 교체는 재배포를
    거치므로 배포 시점으로 전후를 구분할 수 있어 값에 세대 표식을 두지
    않습니다.
    """
    # 개발환경 다른 경우(로컬 vs 배포) 같은 값이 나오지 않게 환경 넣기
    digest = hmac.new(key, f"{environment.value}:{value}".encode(), hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return encoded[:_PSEUDONYM_CHARS]


class LangfuseTelemetry:
    """프로세스가 하나만 소유하는 Langfuse 클라이언트입니다.

    클라이언트를 만들면 SDK가 전역 OpenTelemetry provider를 설치하고, ADK가
    이미 만들고 있는 span이 그리로 흘러갑니다. 우리가 ADK 실행을 다시
    계측하지 않는 이유입니다.
    """

    def __init__(self, client: "Langfuse", settings: LangfuseSettings) -> None:
        self._client = client
        self._settings = settings

    @property
    def client(self) -> "Langfuse":
        """연결별 추적을 만들 때 쓰는 SDK 클라이언트입니다.

        무엇을 어떤 계층으로 기록할지는 그 기능을 소유한 모듈이 정하므로,
        여기서는 클라이언트만 넘기고 기록 규칙은 두지 않습니다.
        """
        return self._client

    @classmethod
    def create(
        cls,
        settings: LangfuseSettings,
        *,
        environment: AppEnvironment,
    ) -> Self | None:
        """설정이 켜져 있고 초기화에 성공했을 때만 클라이언트를 만듭니다."""
        if not settings.enabled:
            return None
        # SDK import도 활성일 때만 합니다. 꺼 둔 배포가 무거워지지 않게 합니다.
        from langfuse import Langfuse

        assert settings.public_key is not None
        assert settings.secret_key is not None
        assert settings.base_url is not None
        try:
            client = Langfuse(
                public_key=settings.public_key,
                secret_key=settings.secret_key.get_secret_value(),
                # 끝의 슬래시가 남으면 `//api/...` 경로가 만들어집니다.
                host=str(settings.base_url).rstrip("/"),
                environment=environment.value,
                sample_rate=settings.sample_rate,
                # NOTE: SDK가 정수 초만 받습니다. 1.0 미만은 0이 되어 무시되고
                # SDK 기본값 5초로 대체됩니다(설정 쪽에도 같은 주의를 적어 뒀습니다).
                timeout=int(settings.export_timeout_seconds),
            )
        except Exception:
            # 추적이 안 붙는다고 요리를 못 하게 만들지는 않습니다.
            log_event(
                logger,
                logging.ERROR,
                "langfuse_client",
                error_code=_LANGFUSE_INIT_FAILED,
                diagnostic_message="Langfuse client initialization failed; tracing is disabled.",
                exc_info=True,
            )
            return None
        return cls(client, settings)

    async def aclose(self) -> None:
        """남은 추적을 내보내고 클라이언트를 닫습니다.

        `shutdown()`이 flush를 포함하므로 따로 부르지 않습니다. 동기 호출이라
        이벤트 루프를 막지 않게 스레드로 넘기고, 종료가 지연되어도 프로세스
        종료를 붙잡지 않도록 상한을 겁니다.
        """
        try:
            async with asyncio.timeout(self._settings.shutdown_timeout_seconds):
                await asyncio.to_thread(self._client.shutdown)
        except Exception:
            # 종료 경로라 어떤 실패도(시간 초과 포함) 나머지 정리를 막으면 안 됩니다.
            log_event(
                logger,
                logging.WARNING,
                "langfuse_client",
                error_code=_LANGFUSE_SHUTDOWN_FAILED,
                diagnostic_message="Langfuse shutdown did not finish within its deadline.",
                exc_info=True,
            )


__all__ = ["LangfuseTelemetry", "pseudonymize"]
