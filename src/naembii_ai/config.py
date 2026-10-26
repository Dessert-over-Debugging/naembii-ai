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
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

NonEmptyString = Annotated[str, Field(min_length=1)]
# 비밀값은 "빠졌는지"만 봐서는 부족합니다. 빈 문자열도 값이라 검증을 통과하는데,
# 그 상태로 서비스가 뜨면 잘못된 설정이 장애가 아니라 조용한 오작동이 됩니다.
NonEmptySecret = Annotated[SecretStr, Field(min_length=1)]
# 요리 세션·사용자 식별자를 가리는 HMAC 키입니다. 빈 키로도 HMAC은 그럴듯한
# 값을 뱉기 때문에, 되돌리기 어렵다는 전제가 깨진 줄 모른 채 원본이 국외로
# 나갑니다. 지금은 그 사고만 막는 하한이며, 이 길이가 전수 대입을 막아 주지는
# 않습니다. 배포 키 강도는 배포 설정이 소유하며, dev·prod에는 64자 키가
# 주입된 상태를 2026-08-27 확인했습니다.
_MIN_PSEUDONYM_KEY_CHARS = 5
PseudonymKey = Annotated[SecretStr, Field(min_length=_MIN_PSEUDONYM_KEY_CHARS)]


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
    """클라이언트 Access Token을 완전히 검증하는 데 필요한 설정입니다.

    Backend가 HS256으로 서명한 access JWT를 같은 공유 비밀로 로컬 검증합니다.
    허용 알고리즘은 Backend 계약이 HS256 하나로 고정하고 있어 설정이 아니라
    검증 어댑터의 코드 불변식입니다.
    """

    # Backend의 사용자용 JWT_SECRET과 같은 환경별 값입니다. 관리자용
    # ADMIN_SECRET은 절대 주입하지 않습니다 — 관리자 토큰은 거부 대상입니다.
    # 하한 32자는 Backend(jjwt)가 기동을 거부하는 256비트 미만 키와 짝을
    # 맞춘 것입니다 — 짧은 비밀은 잘못된 설정이므로 여기서도 기동을 막습니다.
    # NOTE: JWT 검증 설정은 Backend access-token 계약과 함께 변경합니다.
    jwt_secret: Annotated[SecretStr, Field(min_length=32)]
    # 예를 들어 Backend 시각이 12:00:10이고 AI 시각이 12:00:00이면, 방금 발급한
    # 토큰도 AI에는 미래의 토큰처럼 보입니다. 같은 리전을 사용해도 프로세스 간
    # 시계가 잠시 어긋날 수 있어 30초를 허용합니다. 상한이 없으면 잘못 주입된
    # 큰 값이 만료 검증을 약화하므로 최대 5분으로 제한합니다.
    clock_skew_leeway_seconds: Annotated[float, Field(ge=0, le=300)] = 30.0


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
    # 한 번의 발화(input_audio.started~ended)에 허용하는 누적 오디오 바이트입니다.
    # 클라이언트 VAD가 종료 신호를 잃어도 무한 발화가 되지 않게 막습니다.
    max_utterance_bytes: PositiveInt
    inbound_queue_capacity: PositiveInt
    outbound_queue_capacity: PositiveInt
    max_connections: PositiveInt
    max_connections_per_principal: PositiveInt
    # UI 명령 하나가 발행부터 클라이언트 결과 수신까지 쓸 수 있는 전체 시간입니다.
    # 동기 도구라 이 시간 동안 모델 출력이 멈추므로 클라이언트 왕복에 맞춰 짧게
    # 두고, 초과하면 연결을 끊지 않고 모델에 실패를 돌려줍니다.
    client_command_timeout_seconds: PositiveFloat
    # 동시에 클라이언트 결과를 기다릴 수 있는 명령 수입니다.
    # 모델이 도구를 연달아 호출해도 연결별 대기 상태가 무한정 늘지 않게 막습니다.
    max_pending_client_commands: PositiveInt

    @model_validator(mode="after")
    def validate_connection_limits(self) -> Self:
        """사용자별 연결 제한이 프로세스 전체 제한을 넘지 않게 합니다."""
        if self.max_connections_per_principal > self.max_connections:
            raise ValueError("max_connections_per_principal cannot exceed max_connections")
        return self


class AgentSettings(_ConfigurationModel):
    """ADK 실시간 에이전트와 Gemini Live 모델 동작을 관리합니다."""

    # Live API를 지원하는 모델만 유효하므로 배포 설정에서 명시적으로 선택합니다.
    model: NonEmptyString
    # None이면 Provider 기본 음성을 사용합니다.
    voice_name: NonEmptyString | None = None
    language_code: NonEmptyString = "ko-KR"
    # Provider 연결 갱신 시 대화를 이어가기 위한 세션 재개 기능입니다.
    session_resumption_enabled: bool = True
    # 긴 요리 세션에서 컨텍스트 창 초과로 연결이 끊기지 않게 압축합니다.
    context_window_compression_enabled: bool = True
    # 에이전트 세션 정리(Provider 연결 종료)를 기다리는 최대 시간입니다.
    close_timeout_seconds: PositiveFloat = 5.0
    # 업스트림(ADK 런타임·Provider)이 입력을 받을 준비를 마칠 때까지 기다리는
    # 최대 시간입니다. assistant.ready를 보내기 전에 사용하며, 초과하면 세션
    # 시작 실패로 처리해 클라이언트를 READY 상태에 묶어두지 않습니다.
    upstream_ready_timeout_seconds: PositiveFloat = 10.0
    # 어시스턴트 전사에서 내부 도구 응답 형태의 유출을 차단하는 가드입니다.
    # 판정 규칙(허용 문자셋)은 도메인 정책(transcript_guard)이 소유하고,
    # 여기는 켜고 끄는 스위치만 둡니다. 오탐으로 정상 전사가 막히는 상황에
    # 대비한 운영 탈출구라 기본은 켬입니다.
    transcript_guard_enabled: bool = True
    # 전사 등 에이전트 출력이 소비될 때까지 세션 안에 보관할 최대 개수입니다.
    live_output_queue_capacity: PositiveInt = 64
    # Provider로 보내기 전 입력(오디오·활동 신호·진행 상태)을 보관할 최대
    # 개수입니다. Provider 전송이 멈춘 연결이 프로세스 메모리를 무한정 쓰지
    # 않게 막습니다. 하한 4는 발화 하나를 이루는 최소 입력 개수입니다 — 활동
    # 시작·진행 상태·첫 오디오·활동 종료. 소비자가 그 사이에 돌지 않을 수 있어,
    # 이보다 작은 값은 정상 발화 하나도 담지 못해 무조건 실패시킵니다.
    live_input_queue_capacity: Annotated[int, Field(ge=4)] = 256


class ServerSettings(_ConfigurationModel):
    """프로세스 엔트리포인트가 사용하는 ASGI 서버 바인딩 설정입니다."""

    host: NonEmptyString = "0.0.0.0"
    port: Annotated[int, Field(ge=1, le=65535)] = 8000
    # SIGTERM을 받은 뒤 남은 연결 처리를 끝낼 때까지 기다리는 최대 시간입니다.
    # 배포 플랫폼이 컨테이너를 강제 종료하는 시간(예: ECS stopTimeout)보다
    # 짧아야 정리 경로가 중간에 잘리지 않습니다.
    graceful_shutdown_timeout_seconds: PositiveInt = 30


class LangfuseSettings(_ConfigurationModel):
    """모델 실행 추적을 Langfuse로 내보내는 설정입니다.

    비활성이 기본이며, 켜면 필요한 값이 모두 있어야 기동합니다. 자격증명을
    빠뜨린 배포는 외부 장애가 아니라 잘못된 설정이므로 fail-closed입니다.
    """

    enabled: bool = False
    public_key: NonEmptyString | None = None
    secret_key: NonEmptySecret | None = None
    # 리전마다 주소가 다르므로(일본 리전은 별도 호스트) 명시적으로 받습니다.
    base_url: HttpUrl | None = None
    # 전사를 외부로 내보낼지입니다. 켜고 끄는 값이 아니라 명시적 선택으로
    # 두어, 설정 누락으로 콘텐츠가 우연히 나가지 않게 합니다.
    transcript_export_enabled: bool | None = None
    # 요리 세션 식별자를 가명화하는 HMAC 키입니다. 원본 제품 식별자를
    # 국외로 보내지 않으면서 같은 세션을 하나로 묶기 위해 필요합니다.
    session_pseudonym_key: PseudonymKey | None = None
    # 추적을 기록할 비율입니다. trace 단위로 적용되므로, 재접속이 있는 세션의
    # 총비용을 보려면 1.0이어야 합니다. 완전 비활성화는 enabled=False로 합니다.
    sample_rate: Annotated[float, Field(gt=0.0, le=1.0)] = 1.0
    # 발화 하나가 보관하는 전사 길이와 사용량 스냅샷 개수의 상한입니다.
    # Langfuse가 오래 죽어 있어도 연결별 메모리가 자라지 않게 합니다.
    max_transcript_chars_per_interaction: PositiveInt = 4000
    max_usage_snapshots_per_interaction: PositiveInt = 32
    # 종료 시 남은 추적을 내보내는 데 쓰는 상한입니다.
    # NOTE: SDK가 정수 초만 받아, 1.0 미만은 무시되고 기본값 5초로 대체됩니다.
    export_timeout_seconds: PositiveFloat = 3.0
    shutdown_timeout_seconds: PositiveFloat = 5.0

    @model_validator(mode="after")
    def _require_credentials_when_enabled(self) -> Self:
        """활성화했으면 보편 기본값이 없는 값을 모두 요구합니다."""
        if not self.enabled:
            return self
        missing = [
            name
            for name, value in (
                ("public_key", self.public_key),
                ("secret_key", self.secret_key),
                ("base_url", self.base_url),
                ("session_pseudonym_key", self.session_pseudonym_key),
                ("transcript_export_enabled", self.transcript_export_enabled),
            )
            if value is None
        ]
        if missing:
            raise ValueError(
                "langfuse is enabled but these settings are missing: " + ", ".join(sorted(missing))
            )
        return self


class ObservabilitySettings(_ConfigurationModel):
    """로그와 추적처럼 서비스 상태를 확인하는 설정을 관리합니다."""

    log_level: LogLevel = LogLevel.INFO
    # ADK·genai 같은 의존성 로거는 DEBUG/INFO에서 원본 오디오·전사·재개 핸들을
    # 그대로 출력하므로, 서비스 로그 레벨과 무관하게 별도 상한을 둡니다.
    dependency_log_level: LogLevel = LogLevel.WARNING
    langfuse: LangfuseSettings = Field(default_factory=LangfuseSettings)


class AutoscalingSettings(_ConfigurationModel):
    """실행 플랫폼의 종료 보호와 연결 수 보고 설정입니다."""

    enabled: bool = False
    cluster_name: NonEmptyString | None = None
    service_name: NonEmptyString | None = None
    metric_namespace: NonEmptyString = "Naembii/AI"
    interval_seconds: Annotated[float, Field(gt=0, le=60)] = 30.0
    protection_minutes: Annotated[int, Field(ge=2, le=2880)] = 120
    request_timeout_seconds: PositiveFloat = 5.0

    @model_validator(mode="after")
    def require_service_identity(self) -> Self:
        """환경 구분 없는 지표가 섞이지 않도록 활성화 시 이름을 강제합니다."""
        if self.enabled and (not self.cluster_name or not self.service_name):
            raise ValueError("autoscaling requires cluster_name and service_name")
        return self


class Settings(BaseSettings):
    """프로세스 전체 설정을 읽는 유일한 진입점입니다.

    애플리케이션 시작 시 한 번만 생성해 주입하며, 각 모듈은 환경변수를
    직접 읽지 않습니다.
    """

    model_config = SettingsConfigDict(
        env_prefix="NAEMBII_AI_",
        env_nested_delimiter="__",
        env_ignore_empty=True,
        # 공유 기본값(config.yaml, 커밋 대상) 위에 로컬 전용 값
        # (config.local.yaml, gitignore 대상)을 덮어씁니다. 없는 파일은 무시됩니다.
        yaml_file=("config.yaml", "config.local.yaml"),
        yaml_file_encoding="utf-8",
        extra="forbid",
        frozen=True,
        validate_default=True,
        populate_by_name=True,
    )

    environment: AppEnvironment
    auth: AuthSettings
    backend: BackendSettings
    realtime: RealtimeSettings
    agent: AgentSettings
    server: ServerSettings = Field(default_factory=ServerSettings)
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)
    autoscaling: AutoscalingSettings = Field(default_factory=AutoscalingSettings)
    # ECS가 직접 주입하는 주소도 설정 진입점에서만 읽습니다.
    ecs_agent_uri: HttpUrl | None = Field(default=None, validation_alias="ECS_AGENT_URI")

    @model_validator(mode="after")
    def require_ecs_agent(self) -> Self:
        """보호 기능을 켰는데 에이전트가 없으면 서비스를 시작하지 않습니다."""
        if self.autoscaling.enabled and self.ecs_agent_uri is None:
            raise ValueError("autoscaling requires ECS_AGENT_URI")
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """명시적 입력, 환경변수, Secret, YAML(공유→로컬) 순서로 설정을 병합합니다."""
        del cls, dotenv_settings
        return (
            init_settings,
            env_settings,
            file_secret_settings,
            # deep merge라서 로컬 파일이 섹션 일부만 덮어써도 공유 기본값이 유지됩니다.
            YamlConfigSettingsSource(settings_cls, deep_merge=True),
        )


def load_settings() -> Settings:
    """환경변수·Secret 파일·YAML 소스에서 전체 설정을 읽고 검증합니다.

    필수 필드는 설정 소스가 채우므로 생성자 인자 검사를 여기서만 예외 처리합니다.
    """
    return Settings()  # type: ignore[call-arg]


__all__ = [
    "AgentSettings",
    "AppEnvironment",
    "AuthSettings",
    "BackendSettings",
    "LogLevel",
    "ObservabilitySettings",
    "RealtimeSettings",
    "ServerSettings",
    "Settings",
    "load_settings",
]
