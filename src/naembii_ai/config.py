"""프로세스 시작 시 검증하는 타입 기반 애플리케이션 설정입니다."""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

NonEmptyString = Annotated[str, Field(min_length=1)]


class AppEnvironment(StrEnum):
    """서비스가 구분하는 배포 환경입니다."""

    LOCAL = "local"
    TEST = "test"
    DEVELOPMENT = "development"
    STAGING = "staging"
    PRODUCTION = "production"


class LogLevel(StrEnum):
    """구조화 로그에서 허용하는 로그 수준입니다."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class _ConfigurationModel(BaseModel):
    """중첩 설정을 변경할 수 없게 유지하는 공통 모델입니다."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class AuthSettings(_ConfigurationModel):
    """클라이언트 Access Token을 완전히 검증하는 데 필요한 설정입니다."""

    issuer: NonEmptyString
    audience: NonEmptyString
    jwks_url: HttpUrl
    required_token_type: NonEmptyString = "access"
    # 백엔드 인증 계약에서 토큰 종류를 담는 claim 이름 — 백엔드와 최종 합의 전 open question
    token_type_claim: NonEmptyString = "token_type"
    jwks_fetch_timeout_seconds: PositiveFloat = 5.0
    algorithms: tuple[NonEmptyString, ...] = ("RS256",)

    @field_validator("algorithms")
    @classmethod
    def validate_algorithm_allowlist(cls, algorithms: tuple[str, ...]) -> tuple[str, ...]:
        """허용 알고리즘이 비어 있거나 안전하지 않은 `none`이면 거부합니다."""
        if not algorithms:
            raise ValueError("at least one JWT algorithm must be allowed")
        if any(algorithm.casefold() == "none" for algorithm in algorithms):
            raise ValueError("the unsecured JWT 'none' algorithm is not allowed")
        return algorithms


# 주소와 인증값은 배포 환경에서 환경변수로 주입합니다.
class BackendSettings(_ConfigurationModel):
    """Backend 내부 API 연결과 AI 서비스 인증에 필요한 설정입니다."""

    base_url: HttpUrl
    service_credential: SecretStr = Field(min_length=1)
    connect_timeout_seconds: PositiveFloat
    request_timeout_seconds: PositiveFloat


class RealtimeSettings(_ConfigurationModel):
    """동시 실시간 요리비서 Runtime의 운영 제한값을 관리합니다."""

    attach_timeout_seconds: PositiveFloat
    shutdown_grace_seconds: PositiveFloat
    max_text_frame_bytes: PositiveInt  # 한 번에 받을 텍스트 프레임 최대 크기입니다.
    max_binary_frame_bytes: PositiveInt  # 한 번에 받을 오디오 프레임 최대 크기입니다.
    inbound_queue_capacity: PositiveInt
    outbound_queue_capacity: PositiveInt
    max_connections: PositiveInt
    max_connections_per_principal: PositiveInt

    @model_validator(mode="after")
    def validate_connection_limits(self) -> Self:
        """사용자별 연결 제한이 프로세스 전체 제한을 넘지 않게 합니다."""
        if self.max_connections_per_principal > self.max_connections:
            raise ValueError("max_connections_per_principal cannot exceed max_connections")
        return self


class ObservabilitySettings(_ConfigurationModel):
    """로그와 추적처럼 서비스 상태를 확인하는 설정을 관리합니다."""

    log_level: LogLevel = LogLevel.INFO


class Settings(BaseSettings):
    """프로세스 전체 설정을 읽는 유일한 진입점입니다.

    애플리케이션 시작 시 한 번만 생성해 주입하며, 각 모듈은 환경변수를
    직접 읽지 않습니다.
    """

    model_config = SettingsConfigDict(
        env_prefix="NAEMBII_AI_",
        env_nested_delimiter="__",
        env_ignore_empty=True,
        yaml_file="config.yaml",
        yaml_file_encoding="utf-8",
        extra="forbid",
        frozen=True,
        validate_default=True,
    )

    environment: AppEnvironment
    auth: AuthSettings
    backend: BackendSettings
    realtime: RealtimeSettings
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """명시적 입력, 환경변수, Secret, YAML 순서로 설정을 병합합니다."""
        del cls, dotenv_settings
        return (
            init_settings,
            env_settings,
            file_secret_settings,
            YamlConfigSettingsSource(settings_cls),
        )


__all__ = [
    "AppEnvironment",
    "AuthSettings",
    "BackendSettings",
    "LogLevel",
    "ObservabilitySettings",
    "RealtimeSettings",
    "Settings",
]
