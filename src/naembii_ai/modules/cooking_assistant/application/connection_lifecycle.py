"""요리비서 v1 연결 하나의 인증부터 종료까지를 실행합니다."""

import asyncio
import hashlib
import logging
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, NoReturn
from uuid import UUID, uuid4

from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from naembii_ai.config import RealtimeSettings
from naembii_ai.core.logging import (
    bind_log_context,
    get_logger,
    log_event,
    scoped_log_context,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    AssistantAudioChunk,
    ClientAudioChunk,
    ClientTextEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.client_events import (
    AssistantCloseEvent,
    InputAudioEndedEvent,
    InputAudioStartedEvent,
    SessionAttachEvent,
    ToolResultEvent,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.server_events import (
    AssistantClosedEvent,
    AssistantReadyEvent,
    AssistantReadyPayload,
    InputAudioTranscriptEvent,
    ResponseAudioEndedEvent,
    ResponseAudioStartedEvent,
    ResponseCompletedEvent,
    ResponseStartedEvent,
    ResponseTranscriptEvent,
    ServerTextEvent,
    SessionAttachedEvent,
    SessionAttachedPayload,
    TranscriptPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.protocol.shared import (
    AssistantClosePayload,
    AssistantCloseReason,
    ClientContext,
    InteractionPayload,
)
from naembii_ai.modules.cooking_assistant.api.v1.websocket import FrameTooLargeError
from naembii_ai.modules.cooking_assistant.domain import (
    ClientCookingContext,
    ClientTimerState,
    PromptContext,
    VerifiedPrincipal,
)

from .client_commands import ClientCommandBridge
from .ports import (
    AccessTokenVerifier,
    AgentAudioChunk,
    AgentSession,
    AgentSessionError,
    AgentSessionFactory,
    AgentTokenUsage,
    AgentTranscript,
    AgentTurnCompleted,
    AgentTurnInterrupted,
    AgentTurnStarted,
    ConnectionOutcome,
    CookingAssistantTelemetry,
    CookingAssistantTelemetryFactory,
    NullCookingAssistantTelemetry,
    RealtimeConnection,
    SessionBootstrap,
    SessionBootstrapError,
    TokenVerificationError,
)
from .registry import ConnectionRegistry, ConnectionSlot
from .session_runtime import (
    RuntimeClosedError,
    SessionRuntime,
    SessionRuntimeFailure,
)

logger = get_logger(__name__)

# 이 모듈이 남기는 모든 수명주기 로그가 공유하는 이벤트 이름입니다.
# 무엇이 일어났는지는 error_code와 diagnostic_message가 구분합니다.
_LIFECYCLE_EVENT: Final = "cooking_assistant_connection_lifecycle"

# 공개 계약은 오류 이벤트를 의도적으로 생략합니다. 이 종료 코드 매핑은 생성 AsyncAPI의
# x-websocket-close-codes로 공개되므로, 코드를 추가·변경하면 생성기와 계약 테스트를
# 같은 변경에서 갱신해야 합니다. 클라이언트의 의존 범위 합의는 계약 문서 open question 참조.
# 정상 처리 또는 클라이언트 요청에 따른 연결 종료
NORMAL_CLOSE_CODE: Final = 1000
# 인증 실패 또는 프로토콜 정책 위반에 따른 연결 종료
AUTH_OR_PROTOCOL_CLOSE_CODE: Final = 1008
# 허용된 메시지 크기 초과에 따른 연결 종료
MESSAGE_TOO_BIG_CLOSE_CODE: Final = 1009
# 서버 내부 처리 실패에 따른 연결 종료
INTERNAL_ERROR_CLOSE_CODE: Final = 1011
# 동시 연결 수용량 초과에 따른 연결 거부
OVER_CAPACITY_CLOSE_CODE: Final = 1013

# TODO: 정상 상태와 실패 코드를 분리 필요
# 오류 없는 정상 상태 전이
_NO_ERROR: Final = "NONE"
# Authorization 헤더 누락
_AUTHORIZATION_MISSING: Final = "AUTHORIZATION_MISSING"
# Access Token 검증 실패
_TOKEN_VERIFICATION_FAILED: Final = "TOKEN_VERIFICATION_FAILED"
# 전체 또는 사용자별 연결 한도 초과
_CONNECTION_LIMIT_EXCEEDED: Final = "CONNECTION_LIMIT_EXCEEDED"
# 최초 세션 연결 이벤트 대기 시간 초과
_ATTACH_TIMEOUT: Final = "ATTACH_TIMEOUT"
# 허용되지 않은 이벤트 순서 또는 형식
_PROTOCOL_VIOLATION: Final = "PROTOCOL_VIOLATION"
# 백엔드 세션·레시피 문맥 조회 실패
_SESSION_BOOTSTRAP_FAILED: Final = "SESSION_BOOTSTRAP_FAILED"
# 에이전트 세션 시작 실패
_AGENT_SESSION_START_FAILED: Final = "AGENT_SESSION_START_FAILED"
# 시작된 에이전트 세션의 Provider 스트림 중단
_AGENT_SESSION_FAILED: Final = "AGENT_SESSION_FAILED"
# 에이전트 세션 자원 정리 실패
_AGENT_SESSION_CLOSE_FAILED: Final = "AGENT_SESSION_CLOSE_FAILED"
# 클라이언트의 WebSocket 연결 해제
_CLIENT_DISCONNECTED: Final = "CLIENT_DISCONNECTED"
# 서버 종료 등에 따른 연결 작업 취소
_CONNECTION_CANCELLED: Final = "CONNECTION_CANCELLED"
# WebSocket 종료 프레임 전송 실패
_CONNECTION_CLOSE_FAILED: Final = "CONNECTION_CLOSE_FAILED"
# 명시적으로 처리하지 못한 수명주기 예외
_UNEXPECTED_LIFECYCLE_FAILURE: Final = "UNEXPECTED_LIFECYCLE_FAILURE"
# 연결별 큐·writer·종료 처리 실패
_SESSION_RUNTIME_FAILED: Final = "SESSION_RUNTIME_FAILED"
# 허용된 WebSocket 프레임 크기 초과
_FRAME_TOO_LARGE: Final = "FRAME_TOO_LARGE"
# 한 발화의 누적 오디오 상한 초과
_INPUT_LIMIT_EXCEEDED: Final = "INPUT_LIMIT_EXCEEDED"

# 종료 결정의 error_code를 추적용 결말로 묶습니다. 로그는 원인을 세밀하게
# 남기지만 추적 화면에서는 유형별로 모아 보는 편이 유용합니다.
# bootstrap 이전 단계의 코드는 아직 추적이 열리기 전이라 실제로 쓰이지
# 않지만, 나중에 시작 지점이 앞당겨져도 빠진 값이 없도록 함께 적어 둡니다.
_OUTCOME_BY_ERROR_CODE: Final[dict[str, ConnectionOutcome]] = {
    _AUTHORIZATION_MISSING: "protocol_violation",
    _TOKEN_VERIFICATION_FAILED: "protocol_violation",
    _CONNECTION_LIMIT_EXCEEDED: "internal_error",
    _ATTACH_TIMEOUT: "protocol_violation",
    _PROTOCOL_VIOLATION: "protocol_violation",
    _SESSION_BOOTSTRAP_FAILED: "internal_error",
    _AGENT_SESSION_START_FAILED: "agent_failed",
    _INPUT_LIMIT_EXCEEDED: "protocol_violation",
}


class ConnectionState(StrEnum):
    """요리비서 연결 수명주기의 허용된 상태를 정의합니다."""

    # 주로 로그에 현재 상태를 기록하기 위함
    AWAITING_ATTACH = "AWAITING_ATTACH"
    SESSION_ATTACHED = "SESSION_ATTACHED"
    UPSTREAM_CONNECTING = "UPSTREAM_CONNECTING"
    READY = "READY"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"


class _CloseConnection(Exception):
    """단계가 결정한 연결 종료 정보를 단일 실행 경계로 전달합니다."""

    def __init__(
        self,
        *,
        close_code: int,  # 웹소켓 종료 코드 (1000, 1008, 1009, 1011, 1013)
        error_code: str | None,
        log_level: int,
        # 왜 끊었는지 운영자가 로그만 보고 알 수 있게 하는 고정 문구입니다.
        # 각 raise 지점에 미리 적어 둔 리터럴만 넣습니다. 예외 메시지·헤더·
        # 이벤트 본문처럼 외부에서 온 값은 절대 넣지 않습니다.
        diagnostic_message: str | None,
        closed_reason: AssistantCloseReason | None = None,
    ) -> None:
        super().__init__(error_code)
        self.close_code = close_code
        self.error_code = error_code
        self.log_level = log_level
        self.diagnostic_message = diagnostic_message
        self.closed_reason = closed_reason


class ConnectionLifecycleHandler:
    """인증된 연결에 격리된 요리비서 세션을 준비하고 정리합니다."""

    def __init__(
        self,
        *,
        settings: RealtimeSettings,
        token_verifier: AccessTokenVerifier,
        session_bootstrap: SessionBootstrap,
        agent_session_factory: AgentSessionFactory,
        registry: ConnectionRegistry,
        # 인스턴스가 아니라 팩토리를 받습니다. 이 핸들러는 모든 연결이
        # 공유하므로, 관측 상태를 여기 두면 동시 접속자의 기록이 섞입니다.
        telemetry_factory: CookingAssistantTelemetryFactory = NullCookingAssistantTelemetry,
    ) -> None:
        self._settings = settings
        self._token_verifier = token_verifier
        self._session_bootstrap = session_bootstrap
        self._agent_session_factory = agent_session_factory
        self._registry = registry
        self._telemetry_factory = telemetry_factory

    async def __call__(self, connection: RealtimeConnection) -> None:
        """연결 하나의 상태 전이와 단일 정리 경로를 실행합니다."""
        flow = _ConnectionFlow(
            settings=self._settings,
            token_verifier=self._token_verifier,
            session_bootstrap=self._session_bootstrap,
            agent_session_factory=self._agent_session_factory,
            registry=self._registry,
            connection=connection,
            # 연결별 상태는 전부 flow가 소유하므로 관측도 여기서 만듭니다.
            # 연결마다 새 객체 생성 ! , 서로 공유하지 않아야함
            telemetry=self._telemetry_factory(),
        )
        # 비동기로 flow 만들기
        await flow.execute()


@dataclass(slots=True, kw_only=True)
# slots=true : 정의되지 않은 속성 추가 방지
class _ConnectionFlow:
    """연결 하나에만 속하는 상태와 실행 단계를 관리합니다."""

    settings: RealtimeSettings
    token_verifier: AccessTokenVerifier
    session_bootstrap: SessionBootstrap
    agent_session_factory: AgentSessionFactory
    registry: ConnectionRegistry
    connection: RealtimeConnection
    # 이 연결만 쓰는 관측입니다. 기본값은 아무 일도 하지 않는 구현이라
    # 추적을 끈 배포와 대부분의 테스트가 그대로 동작합니다.
    telemetry: CookingAssistantTelemetry = field(default_factory=NullCookingAssistantTelemetry)
    # 연결이 어떻게 끝났는지입니다. 종료 경로가 하나뿐이라 결말도 한 곳에서
    # 읽어야 해서, 각 종료 분기가 이 값을 남기고 정리 단계가 관측에 넘깁니다.
    outcome: ConnectionOutcome = "internal_error"
    # 이 연결에서 몇 번째 사용자 발화인지입니다. 관측 화면에서 순서를 읽는
    # 용도이므로 재접속하면 다시 1부터 셉니다.
    turn_number: int = 0
    state: ConnectionState = ConnectionState.AWAITING_ATTACH
    correlation_id: str | None = None
    user_id_hash: str | None = None
    slot: ConnectionSlot | None = None
    agent_session: AgentSession | None = None
    output_pump: "asyncio.Task[None] | None" = None
    # 업스트림 준비를 기다리는 동안 시작한 소켓 수신입니다. 준비가 먼저 끝나면
    # 이미 읽은 프레임을 잃지 않도록 READY 루프의 첫 수신으로 넘깁니다.
    pending_receive: "asyncio.Task[ClientTextEvent | ClientAudioChunk] | None" = None
    runtime: SessionRuntime | None = None
    # 모델의 UI 명령을 클라이언트 실행으로 위임하는 연결별 브리지입니다.
    client_commands: ClientCommandBridge | None = None
    accepted: bool = False
    should_close_connection: bool = True
    close_code: int = INTERNAL_ERROR_CLOSE_CODE
    closed_reason: AssistantCloseReason | None = None
    # 클라이언트가 소유한 최신 진행 상태 스냅샷입니다. attach와 각
    # input_audio.started에서 갱신되며, 도구 실행(T-009)의 판단 근거가 됩니다.
    current_client_context: ClientCookingContext | None = None
    # 이번 발화에서 아직 모델에 넣지 않은 진행 상태입니다. 첫 오디오 직전까지
    # 들고 있다가 보냅니다(아래 _forward_utterance_audio 참고).
    pending_context_update: ClientCookingContext | None = None
    # 클라이언트 VAD 발화 경계(started~ended) 상태와 누적 오디오 크기입니다.
    user_speaking: bool = False
    utterance_bytes: int = 0

    # 아직 close 이벤트를 보내지 않은 응답 interaction입니다. 출력 펌프가 갱신하고
    # 발화 시작 처리가 읽어, 어떤 대기 출력을 무효화할지 판단합니다.
    open_interaction_id: UUID | None = None
    # 대기 출력을 무효화한 interaction입니다. 무효화 이후 Provider 완료 신호가
    # 뒤늦게 소비되어도 close 이벤트만 따로 나가지 않게 막습니다(시작 이벤트를
    # 이미 버렸으므로 계약 순서가 깨집니다).
    invalidated_interaction_id: UUID | None = None

    async def execute(self) -> None:
        """단계 실행에서 발생한 종료 결정을 매핑한 뒤 항상 정리합니다."""
        # 이 연결의 모든 로그가 같은 식별자를 달도록 문맥을 먼저 엽니다.
        # 아직 모르는 값은 None으로 두고 확인되는 시점에 다시 바인딩합니다.
        # 자식 태스크는 생성 시점의 문맥을 복사하므로, 태스크를 만들기 전에
        # 값이 채워져 있어야 그 태스크의 로그에도 실립니다.
        with scoped_log_context(
            capability="cooking_assistant",
            correlation_id=None,
            user_id_hash=None,
        ):
            await self._execute_within_log_context()

    async def _execute_within_log_context(self) -> None:
        """연결 로그 문맥 안에서 실제 단계 실행과 정리를 수행합니다."""
        try:
            await self._run_flow()
            # 오류별 종료 정책
        except _CloseConnection as decision:
            self._apply_close_decision(decision)
        except FrameTooLargeError:
            self.close_code = MESSAGE_TOO_BIG_CLOSE_CODE
            self.outcome = "protocol_violation"
            self._log_lifecycle(
                logging.WARNING,
                error_code=_FRAME_TOO_LARGE,
                diagnostic_message="Client frame exceeded the transport size limit.",
            )
        except ValidationError:
            # TODO: 전송 계층과 내부 모델의 검증 실패를 분리해 종료 코드를 정확히 매핑합니다.
            self.close_code = AUTH_OR_PROTOCOL_CLOSE_CODE
            self.outcome = "protocol_violation"
            self._log_lifecycle(
                logging.WARNING,
                error_code=_PROTOCOL_VIOLATION,
                diagnostic_message="Client event failed schema validation.",
            )
        except (SessionRuntimeFailure, RuntimeClosedError):
            self.close_code = INTERNAL_ERROR_CLOSE_CODE
            self.outcome = "runtime_failed"
            self._log_lifecycle(
                logging.ERROR,
                error_code=_SESSION_RUNTIME_FAILED,
                diagnostic_message="Connection runtime queue or writer failed.",
                # 내부 실패라 어느 단계에서 깨졌는지가 필요합니다.
                exc_info=True,
            )
        except AgentSessionError:
            # 시작 실패는 _CloseConnection으로 변환되므로 여기 도달하는 것은
            # READY 이후 Provider 스트림 중단뿐입니다.
            self.close_code = INTERNAL_ERROR_CLOSE_CODE
            self.outcome = "agent_failed"
            self._log_lifecycle(
                logging.ERROR,
                error_code=_AGENT_SESSION_FAILED,
                diagnostic_message="Provider stream stopped after the session was ready.",
                exc_info=True,
            )
        except WebSocketDisconnect:
            self.should_close_connection = False
            self.outcome = "client_disconnected"
            self._log_lifecycle(
                logging.INFO,
                error_code=_CLIENT_DISCONNECTED,
                diagnostic_message="Client closed the WebSocket.",
            )
        except asyncio.CancelledError:
            self.close_code = INTERNAL_ERROR_CLOSE_CODE
            self.outcome = "cancelled"
            self._log_lifecycle(
                logging.INFO,
                error_code=_CONNECTION_CANCELLED,
                diagnostic_message="Connection task was cancelled, usually by shutdown.",
            )
            raise
        except Exception:
            self.close_code = INTERNAL_ERROR_CLOSE_CODE
            self.outcome = "internal_error"
            self._log_lifecycle(
                logging.ERROR,
                error_code=_UNEXPECTED_LIFECYCLE_FAILURE,
                diagnostic_message="Lifecycle raised an exception with no specific handler.",
                # 예상하지 못한 실패라 예외 종류와 발생 위치가 유일한 단서입니다.
                exc_info=True,
            )
        finally:
            await self._cleanup()

    async def _run_flow(self) -> None:
        """연결 준비부터 정상 이벤트 처리까지의 단계 순서를 고정합니다."""
        principal = await self._authenticate()
        await self._acquire_slot(principal)
        await self._accept_and_create_runtime()
        attach_event = await self._await_attach()
        prompt_context = await self._bootstrap_prompt_context(principal, attach_event)
        # 백엔드가 세션 소유권을 확인해 준 뒤에야 추적을 엽니다. 그 전 단계의
        # 실패(인증·수용량·bootstrap)는 귀속시킬 요리 세션이 없습니다.
        bootstrap_context = prompt_context.bootstrap_context
        self.telemetry.begin_connection(
            cooking_session_id=str(bootstrap_context.session.cooking_session_id),
            user_id=principal.user_id,
            recipe_title=bootstrap_context.recipe.name,
            total_steps=len(bootstrap_context.steps),
        )
        self._create_client_command_bridge(prompt_context)
        await self._send_session_attached()
        await self._start_agent_session(principal, prompt_context)
        await self._send_assistant_ready()
        await self._serve_ready_events()

    async def _authenticate(self) -> VerifiedPrincipal:
        """검증 전 연결 상태에 사용자 식별 정보가 남지 않게 인증합니다."""
        authorization_header = self.connection.authorization_header
        if not authorization_header:
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_AUTHORIZATION_MISSING,
                diagnostic_message="Authorization header was missing.",
                log_level=logging.WARNING,
            )

        try:
            principal = await self.token_verifier.verify(authorization_header)
        except TokenVerificationError:
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_TOKEN_VERIFICATION_FAILED,
                diagnostic_message="Access token verification failed.",
                log_level=logging.WARNING,
            ) from None

        self.user_id_hash = self._hash_user_id(principal.user_id)
        # 인증 이후의 모든 로그가 같은 가명 식별자를 달게 합니다.
        bind_log_context(user_id_hash=self.user_id_hash)
        return principal

    async def _acquire_slot(self, principal: VerifiedPrincipal) -> None:
        """인증된 사용자 기준의 연결 한도를 런타임 생성 전에 적용합니다."""
        self.slot = await self.registry.acquire(principal.user_id)
        # 연결 할 수 있는 자리가 있는지, 사용자별 1개씩 연결이 되었는지
        if self.slot is None:
            raise _CloseConnection(
                close_code=OVER_CAPACITY_CLOSE_CODE,
                error_code=_CONNECTION_LIMIT_EXCEEDED,
                diagnostic_message="Connection limit was already reached.",
                log_level=logging.WARNING,
            )

    async def _accept_and_create_runtime(self) -> None:
        """수락 뒤 실패도 승인된 소켓 정리 경로로 보내도록 상태를 먼저 기록합니다."""
        await self.connection.accept()
        self.accepted = True
        self.runtime = SessionRuntime(
            connection=self.connection,
            inbound_queue_capacity=self.settings.inbound_queue_capacity,
            outbound_queue_capacity=self.settings.outbound_queue_capacity,
            shutdown_grace_seconds=self.settings.shutdown_grace_seconds,
        )
        self._log_lifecycle(
            logging.INFO,
            error_code=_NO_ERROR,
        )

    async def _await_attach(self) -> SessionAttachEvent:
        """최초 유효 연결 이벤트만 다음 준비 단계로 전달합니다."""
        """WebSocket 수락한 직후, 클라이언트의 첫 이벤트가 session.attach인지 (요청)"""

        # 이미 생성된 런타임
        runtime = self.runtime
        assert runtime is not None
        try:
            async with asyncio.timeout(self.settings.attach_timeout_seconds):
                first_event = await self._receive()
        except TimeoutError:
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_ATTACH_TIMEOUT,
                diagnostic_message="First client event did not arrive before the attach timeout.",
                log_level=logging.WARNING,
            ) from None

        if isinstance(first_event, AssistantCloseEvent):
            # 세션을 연결하지 않고, 바로 종료를 요청한 경우
            # TO DO: 이런 경우가 필요할까? 논의 필요
            raise _CloseConnection(
                close_code=NORMAL_CLOSE_CODE,
                error_code=None,
                diagnostic_message=None,
                log_level=logging.INFO,
                closed_reason=first_event.payload.reason,
            )
        if not isinstance(first_event, SessionAttachEvent):
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_PROTOCOL_VIOLATION,
                diagnostic_message="First client event was not session.attach.",
                log_level=logging.WARNING,
            )

        self.correlation_id = str(uuid4())
        # 런타임·에이전트 태스크가 만들어지기 전에 바인딩해야 그 태스크의
        # 로그도 같은 연결로 묶입니다.
        bind_log_context(correlation_id=self.correlation_id)
        return first_event

    async def _bootstrap_prompt_context(
        self,
        principal: VerifiedPrincipal,
        attach_event: SessionAttachEvent,
    ) -> PromptContext:
        """신뢰 주체와 클라이언트 스냅샷을 분리해 프롬프트 문맥을 만듭니다."""
        client_context = self._translate_client_context(attach_event.payload.client_context)
        # 계약상 최신 진행 상태는 attach와 각 발화 시작에서 갱신됩니다.
        self.current_client_context = client_context
        assert self.correlation_id is not None
        try:
            bootstrap_context = await self.session_bootstrap.bootstrap(  # 백엔드 요청
                cooking_session_id=str(attach_event.payload.cooking_session_id),
                verified_user_id=principal.user_id,
                correlation_id=self.correlation_id,
            )
        except SessionBootstrapError:
            raise _CloseConnection(
                close_code=INTERNAL_ERROR_CLOSE_CODE,
                error_code=_SESSION_BOOTSTRAP_FAILED,
                diagnostic_message="Backend did not return cooking session context.",
                log_level=logging.ERROR,
            ) from None

        return PromptContext(
            bootstrap_context=bootstrap_context,
            initial_client_context=client_context,
        )

    def _create_client_command_bridge(self, prompt_context: PromptContext) -> None:
        """검증된 레시피 문맥으로 연결 전용 도구 브리지를 만듭니다.

        모델이 만든 단계 번호를 신뢰하지 않으려면 백엔드가 준 실제 단계 집합이
        필요하므로, bootstrap이 끝난 뒤에 만듭니다.
        """
        runtime = self.runtime
        assert runtime is not None
        self.client_commands = ClientCommandBridge(  # 실제 집합에서 인덱스 기반으로 정보 뽑기
            runtime=runtime,
            allowed_step_indexes=frozenset(
                step.step_index
                for step in prompt_context.bootstrap_context.steps
                # 반복문 돌면서 step_index 넣기
            ),
            # Backend 계약상 모든 단계에 영상 끝 시각이 있으므로, 그 최댓값이
            # 모델 seek의 상한입니다(영상 길이 자체는 추정하지 않습니다).
            max_seek_position_ms=max(
                step.video_end_ms
                for step in prompt_context.bootstrap_context.steps
                # 영상 마지막 최대 ms 찾기
            ),
            timeout_seconds=self.settings.client_command_timeout_seconds,
            max_pending_commands=self.settings.max_pending_client_commands,
            # 브리지와 관측은 둘 다 이 연결만의 것이라 그대로 넘깁니다.
            telemetry=self.telemetry,
        )

    async def _send_session_attached(self) -> None:
        """상태 관측이 성공 이벤트 전송보다 먼저 기록되게 유지합니다."""
        runtime = self.runtime

        assert runtime is not None
        # 만약 runtime이 None이면, assert error

        self.state = ConnectionState.SESSION_ATTACHED
        self._log_lifecycle(
            logging.INFO,
            error_code=_NO_ERROR,
        )
        await runtime.send_event(
            SessionAttachedEvent(
                type="session.attached",
                payload=SessionAttachedPayload(accepting_audio=False),
            )
        )

    """ 하는 일
    1. 상태를 UPSTREAM_CONNECTING으로 바꾸고
    2. ADKfactory 호출
    3. 실패하면 _CloseConnection 발생
    """

    async def _start_agent_session(
        self,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
    ) -> None:
        """업스트림 준비를 기다리는 동안에도 클라이언트 종료 요청을 관측합니다.

        업스트림 연결은 몇 초가 걸릴 수 있고, 계약상 `assistant.close`는 어느
        상태에서든 받아들여야 하므로 시작 작업과 소켓 수신을 함께 기다립니다.
        준비 완료 전에는 종료 요청 외의 이벤트를 허용하지 않습니다.
        """
        self.state = ConnectionState.UPSTREAM_CONNECTING  # 음성 비서 전송 가능 !
        self._log_lifecycle(
            logging.INFO,
            error_code=_NO_ERROR,
        )
        runtime = self.runtime
        client_commands = self.client_commands
        assert runtime is not None
        assert client_commands is not None
        start_task = asyncio.create_task(
            self.agent_session_factory.start(
                principal=principal,
                prompt_context=prompt_context,
                client_commands=client_commands,
            ),
            name="cooking-assistant-agent-start",
        )
        # 소켓 수신은 취소하지 않고 넘겨줍니다. 이미 읽은 프레임을 잃지 않도록,
        # 시작이 먼저 끝나면 이 작업 그대로 READY 루프의 첫 수신이 됩니다.
        receive_task = asyncio.create_task(
            self.connection.receive(),
            name="cooking-assistant-socket-receive",
        )
        failure_task = asyncio.create_task(
            runtime.wait_for_failure(),
            name="cooking-assistant-runtime-failure",
        )
        try:
            await asyncio.wait(
                {start_task, receive_task, failure_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            # 팩토리는 취소되어도 이미 만든 Provider 자원을 스스로 정리합니다.
            if not start_task.done():
                start_task.cancel()
            failure_task.cancel()
            await asyncio.gather(start_task, failure_task, return_exceptions=True)
            if receive_task.done() or start_task.cancelled():
                # 결과를 쓰지 못하는 수신은 남겨두지 않고 여기서 정리합니다.
                receive_task.cancel()
                await asyncio.gather(receive_task, return_exceptions=True)
            else:
                # close 전송 -> 수신을 기다리지만, 취소로 close 이벤트 버림
                # <-> _receive() 다시 호출 -> 서로 서로를 기다리는 상황
                # pending_receive를 남겨, _serve_ready_events()에서 받을 수 있도록
                self.pending_receive = receive_task

        # 시작이 끝났다면 정리 경로가 반드시 닫도록 소유권을 먼저 넘깁니다.
        if not start_task.cancelled() and start_task.exception() is None:
            self.agent_session = start_task.result()

        if receive_task.done() and not receive_task.cancelled():
            # 정상종료 한 경우
            receive_error = receive_task.exception()
            if receive_error is not None:
                # 대기 중 발생한 연결 해제는 그대로 전파합니다.
                raise receive_error
            pending_event = receive_task.result()
            if isinstance(pending_event, AssistantCloseEvent):
                raise _CloseConnection(
                    close_code=NORMAL_CLOSE_CODE,
                    error_code=None,
                    diagnostic_message=None,
                    log_level=logging.INFO,
                    closed_reason=pending_event.payload.reason,
                )
            # 준비 완료를 알리기 전에는 오디오·발화 신호를 받지 않습니다.
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_PROTOCOL_VIOLATION,
                diagnostic_message="Client sent a non-close event before assistant.ready.",
                log_level=logging.WARNING,
            )

        if not failure_task.cancelled():
            runtime_failure = failure_task.exception()
            if runtime_failure is not None:
                raise runtime_failure

        if self.agent_session is None:
            # 어댑터가 AgentSessionError 계층으로 변환한 예상 실패만 여기서 처리합니다.
            # 그 외 예외는 execute의 _UNEXPECTED_LIFECYCLE_FAILURE 경로로 전파됩니다.
            start_error = None if start_task.cancelled() else start_task.exception()
            if start_error is not None and not isinstance(start_error, AgentSessionError):
                raise start_error
            raise _CloseConnection(
                close_code=INTERNAL_ERROR_CLOSE_CODE,
                error_code=_AGENT_SESSION_START_FAILED,
                diagnostic_message="Agent session did not reach the ready state.",
                log_level=logging.ERROR,
            )

    async def _send_assistant_ready(self) -> None:
        """준비 상태 로그가 클라이언트 이벤트보다 먼저 남도록 순서를 유지합니다."""
        runtime = self.runtime
        assert runtime is not None
        self.state = ConnectionState.READY
        self._log_lifecycle(
            logging.INFO,
            error_code=_NO_ERROR,
        )
        await runtime.send_event(
            AssistantReadyEvent(
                type="assistant.ready",
                # client에 ready 이벤트를 보냄
                payload=AssistantReadyPayload(accepting_audio=True),
            )
        )

    async def _serve_ready_events(self) -> None:
        """준비 상태에서 종료·발화 경계·오디오 입력 정책을 적용합니다."""
        runtime = self.runtime
        agent_session = self.agent_session
        assert runtime is not None
        assert agent_session is not None
        # 에이전트 출력(오디오·전사·턴 경계)을 공개 이벤트로 변환해 단일
        # writer 큐로 보냅니다. runtime이 소유한 자식 작업이라 연결 종료 시
        # 함께 회수됩니다.
        self.output_pump = runtime.spawn(
            self._pump_agent_outputs(runtime, agent_session),
            name="cooking-assistant-output-pump",
        )
        while True:
            event = await self._receive()
            if isinstance(event, AssistantCloseEvent):
                raise _CloseConnection(
                    close_code=NORMAL_CLOSE_CODE,
                    error_code=None,
                    diagnostic_message=None,
                    log_level=logging.INFO,
                    closed_reason=event.payload.reason,
                )
            if isinstance(event, SessionAttachEvent):
                raise _CloseConnection(
                    close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                    error_code=_PROTOCOL_VIOLATION,
                    diagnostic_message="Client sent session.attach twice on one connection.",
                    log_level=logging.WARNING,
                )
            if isinstance(event, InputAudioStartedEvent):
                self._begin_utterance(runtime, agent_session, event)
            elif isinstance(event, InputAudioEndedEvent):
                self._end_utterance(agent_session)
            elif isinstance(event, ClientAudioChunk):
                self._forward_utterance_audio(agent_session, event)
            elif isinstance(event, ToolResultEvent):
                self._apply_tool_result(event)

    def _apply_tool_result(self, event: ToolResultEvent) -> None:
        """상관되는 명령이 있을 때만 결과와 클라이언트 진행 상태를 받아들입니다."""
        client_commands = self.client_commands  # 이전에 보낸 명령이어야함
        assert client_commands is not None
        if not client_commands.resolve(event.payload):
            # 시간 초과·취소 뒤 도착했거나 알 수 없는 식별자입니다. 계약 위반으로
            # 끊지 않고(늦은 회신은 정상적인 경합 결과) 신뢰 상태도 바꾸지 않습니다.
            return
        # 계약상 tool.result는 실행 이후의 최신 진행 상태를 함께 전달합니다.
        self.current_client_context = self._translate_client_context(event.payload.client_context)

    def _begin_utterance(
        self,
        runtime: SessionRuntime,
        agent_session: AgentSession,
        event: InputAudioStartedEvent,
    ) -> None:
        """발화 경계를 검증하고 클라이언트 진행 상태를 갱신한 뒤 시작을 알립니다."""
        if self.user_speaking:
            # 종료 신호 없는 중복 시작은 계약 위반입니다.
            # 시작 -> 시작 : 오류 !
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_PROTOCOL_VIOLATION,
                diagnostic_message="Client started an utterance while one was already open.",
                log_level=logging.WARNING,
            )
        # 명세: 발화 시작은 기존 응답 중단을 함께 뜻하므로, 아직 나가지 않은
        # 그 응답의 출력을 무효화합니다.
        #
        # 아직 start_user_activity를 호출하지
        # 않았으니 이번 발화가 만들 새 응답의 출력이 큐에 있을 수는 없습니다.
        #
        # 오디오는 항상 버립니다(클라이언트도 이 신호를 보내기 전에 재생과
        # 버퍼를 정리하므로 재생되지 않습니다).
        #
        # 응답 이벤트는 아직 끝나지 않은
        # interaction의 것만 버려, 이미 정상 완료된 턴의 종단 이벤트는 지킵니다.
        # (이벤트가 섞이지 않도록)

        # 발화 시작은 대기 중인 UI 명령도 무효로 만듭니다. 취소된 명령의 아직
        # 나가지 않은 tool.call도 함께 회수해, 사용자가 방금 뒤집은 조작이
        # 뒤늦게 실행되지 않게 합니다.
        client_commands = self.client_commands
        assert client_commands is not None
        invalidated_tags = set(
            client_commands.begin_utterance(open_interaction_id=self.open_interaction_id)
        )
        if self.open_interaction_id is not None:
            invalidated_tags.add(self.open_interaction_id)
        # 전체 꺼냈다가 삭제해야하는 것만 삭제하고 넣기
        runtime.discard_interrupted_output(invalidated_tags=frozenset(invalidated_tags))
        if self.open_interaction_id is not None:
            """
            응답 A 시작
            → response.started(A), audio(A)가 송신 큐에 쌓임

            사용자 끼어들기
            → 송신 큐에서 A 출력 삭제
            → invalidated_interaction_id = A

            (통신 네트워크 지연)

            조금 뒤 Provider의 AgentTurnCompleted(A) 도착
            → A는 이미 무효화된 응답인지 확인
            → audio.ended(A), completed(A) 전송하지 않음
            """
            self.invalidated_interaction_id = self.open_interaction_id
        # 명세: 발화 시작마다 클라이언트 소유 진행 상태를 검증·갱신합니다.
        client_context = self._translate_client_context(event.payload.client_context)
        self.current_client_context = client_context
        # 모델에는 지금 넣지 않고 첫 오디오까지 들고 갑니다. 이유는 두 가지입니다.
        # ① 발화 경계(activity) 밖의 입력은 이 발화의 턴에 포함되지 않고,
        # ② 오디오가 하나도 없는 발화에서 보내면 모델이 진행 상태 자체에
        #    답해 버립니다.
        self.pending_context_update = client_context
        self.user_speaking = True
        self.utterance_bytes = 0
        # 입력 전사는 응답 턴 없이도 오고, 끼어들기에서는 여기가 Provider
        # 중단 신호보다 앞섭니다. 그래서 사용자 전사의 귀속 경계는 응답이
        # 아니라 이 시점입니다. 단계 번호도 여기서 확정해 두어야, 펌프가
        # 뒤늦게 응답을 열 때 이미 다음 발화의 단계를 읽지 않습니다.
        self.turn_number += 1
        self.telemetry.begin_utterance(
            step_index=client_context.current_step_index,
            turn_number=self.turn_number,
        )
        agent_session.start_user_activity()

    # NOTE: 현재 설계 기준 -> input_audio.started ~ ended 사이의 상태를
    # 기억하기 위해 user_speaking 사용
    def _end_utterance(self, agent_session: AgentSession) -> None:
        """발화 종료 신호를 검증하고 Provider에 전달합니다."""
        if not self.user_speaking:
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_PROTOCOL_VIOLATION,
                diagnostic_message="Client sent input_audio.ended without an open utterance.",
                log_level=logging.WARNING,
            )
        self.user_speaking = False
        # 발화가 닫힌 뒤에야 이 발화에 답하는 새 응답이 생길 수 있다고 알립니다.
        self._client_commands().end_utterance()
        agent_session.end_user_activity()

    def _forward_utterance_audio(
        self,
        agent_session: AgentSession,
        chunk: ClientAudioChunk,
    ) -> None:
        """발화 중에만 오디오를 받고 발화당 누적 상한을 강제합니다."""
        if not self.user_speaking:
            # input_audio.started 없이 온 오디오는 계약 위반입니다.
            raise _CloseConnection(
                close_code=AUTH_OR_PROTOCOL_CLOSE_CODE,
                error_code=_PROTOCOL_VIOLATION,
                diagnostic_message="Client sent audio without an open utterance.",
                log_level=logging.WARNING,
            )

        # 내용이 없는 프레임도 발화 예산에서 최소 1바이트를 씁니다. 공짜로 두면
        # 어떤 상한에도 걸리지 않는 프레임을 끝없이 보낼 수 있습니다(1바이트짜리
        # 프레임이 이미 이 예산으로 막히는 것과 같은 기준으로 맞춥니다).

        # 빈 프레임 -> 0 bytes로 계산, 이를 방지하기 위해 최소 1을 소비
        # (두 값 중 큰 값을 고르기 때문에, 빈 프레임일때만 더하기)
        self.utterance_bytes += max(len(chunk.data), 1)
        if self.utterance_bytes > self.settings.max_utterance_bytes:
            # 종료 신호를 잃은 클라이언트가 무한 발화가 되지 않게 막습니다.
            raise _CloseConnection(
                close_code=MESSAGE_TOO_BIG_CLOSE_CODE,
                error_code=_INPUT_LIMIT_EXCEEDED,
                diagnostic_message="Utterance exceeded the accumulated audio limit.",
                log_level=logging.WARNING,
            )
        if not chunk.data:
            # 빈 프레임은 발화 내용이 아닙니다. 이걸 첫 오디오로 세면 문맥만 담긴
            # 턴이 만들어져, 사용자가 말하지 않았는데 모델이 진행 상태에 답합니다.
            return
        pending_context = self.pending_context_update
        if pending_context is not None:
            # 명세: 각 발화는 최신 진행 상태를 기준으로 합니다. 시스템 프롬프트는
            # 연결 시점에 고정되므로, 이후의 변화는 이 경로로만 모델에 닿습니다.
            # 발화 경계 안이면서 첫 오디오보다 앞서야 이 발화의 턴에 포함됩니다.

            # NOTE: 프롬프트 비용 최적화 고민 포인트
            self.pending_context_update = None
            agent_session.update_client_context(pending_context)
        agent_session.send_audio_chunk(chunk.data)

    async def _pump_agent_outputs(
        self,
        runtime: SessionRuntime,
        agent_session: AgentSession,
    ) -> None:
        """에이전트 출력 스트림을 v1 공개 이벤트 순서로 변환해 전송합니다.

        interaction_id는 전송 계약의 식별자이므로 어댑터가 아닌 이곳에서
        발급하며, 하나의 턴에 대해 response.started → response.audio.started →
        binary audio → response.audio.ended → response.completed 순서를
        보장합니다. 중단된 턴은 계약대로 종단 이벤트 없이 폐기합니다.
        """
        interaction_id: UUID | None = None
        audio_started = False

        # 비동기 반복문 실행
        async for output in agent_session.outputs():
            if isinstance(output, AgentTurnStarted):
                if interaction_id is None:
                    interaction_id = await self._start_response(runtime)
            elif isinstance(output, AgentAudioChunk):
                # 방어: 시작 신호 없이 온 오디오도 공개 순서를 지켜 턴을 엽니다.
                if interaction_id is None:
                    interaction_id = await self._start_response(runtime)
                # 대기 전환이 나간 응답의 음성은 보내지 않습니다. 판정과 큐 삽입 사이에
                # await가 없어야 tool.call 뒤로 음성이 새지 않습니다.
                if self._client_commands().is_output_silenced(interaction_id):
                    continue
                if not audio_started:
                    audio_started = True
                    await runtime.send_event(
                        ResponseAudioStartedEvent(
                            type="response.audio.started",
                            payload=InteractionPayload(interaction_id=interaction_id),
                        ),
                        tag=interaction_id,
                    )
                # Provider 조각이 공개 프레임 상한보다 크면 나눠서 보냅니다.
                frame_limit = self.settings.max_binary_frame_bytes  # 세팅에서 바꿀 수 있음
                data = output.data
                for offset in range(0, len(data), frame_limit):
                    # 프레임마다 양보하므로 그사이 대기 전환이 나갔는지 다시 봅니다.
                    if self._client_commands().is_output_silenced(interaction_id):
                        break
                    await runtime.send_audio(
                        AssistantAudioChunk(data=data[offset : offset + frame_limit])
                    )
            elif isinstance(output, AgentTranscript):
                # 관측을 먼저 남깁니다. 전송이 실패하면 연결이 끝나는데, 이미
                # 만들어진 전사는 그 전에 기록되어 있어야 합니다.
                self.telemetry.record_transcript(output)
                if output.source == "assistant" and self._client_commands().is_output_silenced(
                    interaction_id
                ):
                    # 대기 전환 뒤의 어시스턴트 자막은 보내지 않습니다. 관측 기록은
                    # 위에서 남겼습니다. 사용자 전사는 그대로 보냅니다.
                    continue
                # 어시스턴트 전사는 진행 중인 응답에 속하므로 같은 태그를 답니다.
                # 사용자 발화 전사는 응답과 무관하므로 태그하지 않습니다.
                await runtime.send_event(
                    self._translate_transcript(output),
                    tag=interaction_id if output.source == "assistant" else None,
                )
            elif isinstance(output, AgentTokenUsage):
                # 공개 계약에 없는 관측 전용 출력이라 클라이언트로는 나가지
                # 않습니다. 어댑터가 사용량을 턴 경계보다 먼저 큐에 넣으므로,
                # 완료와 같은 이벤트에 실려 온 값도 응답이 닫히기 전에 닿습니다.
                self.telemetry.record_token_usage(output)
            elif isinstance(output, AgentTurnInterrupted):
                # 중단된 interaction에는 audio.ended·completed를 보내지 않고,
                # 아직 나가지 않은 이 턴의 출력(오디오와 응답 이벤트)도
                # 무효화합니다(계약 Barge-in). 펌프가 유일한 생산자이고 도착
                # 순서대로 처리하므로, 이 시점의 대기 출력은 모두 중단된 턴의
                # 것입니다. 이미 나간 response.started는 되돌릴 수 없습니다.
                #
                # Provider가 중단을 확인해 준 시점이므로, 발화 시작 이후 열어 둔
                # "옛 턴 호출이 도착할 수 있는 구간"도 여기서 닫습니다.
                invalidated_tags = set(self._client_commands().notify_response_interrupted())
                if interaction_id is not None:
                    invalidated_tags.add(interaction_id)
                runtime.discard_interrupted_output(invalidated_tags=frozenset(invalidated_tags))
                self.telemetry.end_interaction(outcome="interrupted")
                self.open_interaction_id = None
                self.invalidated_interaction_id = None
                interaction_id = None
                audio_started = False
            elif isinstance(output, AgentTurnCompleted):
                # 완료도 옛 턴이 해소됐다는 증거이므로 같은 구간을 닫습니다.
                self._client_commands().notify_response_completed()
                # Provider가 완료한 턴은 더 이상 중단 대상이 아니므로, 종단
                # 이벤트를 큐에 넣기 전에 "진행 중" 표시를 내립니다. 이 사이에
                # 발화가 시작돼도 완료된 턴의 종단 이벤트는 지켜집니다.
                self.open_interaction_id = None
                # 이전 대화 삭제 -> gemini 응답 종료 이벤트 -> 이 종료 이벤트를 보내지 않음

                # 완료 신호가 무효화보다 늦게 소비된 경우입니다. 시작 이벤트를
                # 이미 버렸으므로 이 턴은 중단된 것으로 마감합니다.
                completed_after_invalidation = (
                    interaction_id is not None and interaction_id == self.invalidated_interaction_id
                )
                if completed_after_invalidation:
                    interaction_id = None
                self.invalidated_interaction_id = None
                # 계약이 중단으로 마감한 턴은 관측에도 중단으로 남깁니다.
                # Provider 신호만 보고 완료로 적으면 실제로 사용자에게 닿지
                # 않은 응답이 정상 완료로 기록됩니다.
                self.telemetry.end_interaction(
                    outcome="interrupted" if completed_after_invalidation else "completed"
                )
                if interaction_id is not None:
                    if audio_started:
                        await runtime.send_event(
                            ResponseAudioEndedEvent(
                                type="response.audio.ended",
                                payload=InteractionPayload(interaction_id=interaction_id),
                            ),
                            tag=interaction_id,
                        )
                    await runtime.send_event(
                        ResponseCompletedEvent(
                            type="response.completed",
                            payload=InteractionPayload(interaction_id=interaction_id),
                        ),
                        tag=interaction_id,
                    )
                interaction_id = None
                audio_started = False

    def _open_interaction(self) -> UUID:
        """새 응답 interaction을 발급하고 진행 중 표시를 남깁니다.

        표시는 이벤트를 큐에 넣기 전에 세워야, 그 사이에 도착한 발화 시작이
        이 응답의 대기 출력을 무효화할 수 있습니다.
        """
        interaction_id = uuid4()
        self.open_interaction_id = interaction_id
        return interaction_id

    async def _start_response(self, runtime: SessionRuntime) -> UUID:
        """새 응답을 열고 `response.started`를 보낸 뒤 도구 발행을 허가합니다.

        계약상 `tool.call`은 `response.started` 뒤에만 나갈 수 있는데, 큐에 넣는
        사이에 양보가 일어나 그 시작 이벤트가 무효화될 수 있습니다. 그래서 삽입
        직후 아직 같은 응답이 유효할 때만 도구 브리지의 게이트를 엽니다.
        """
        interaction_id = self._open_interaction()
        # 오디오만 온 방어 경로도 이 함수를 지나므로, 응답이 열리는 모든
        # 길이 한 곳에서 관측됩니다.
        self.telemetry.begin_interaction(interaction_id=interaction_id)
        await runtime.send_event(
            ResponseStartedEvent(
                type="response.started",
                payload=InteractionPayload(interaction_id=interaction_id),
            ),
            tag=interaction_id,
        )
        if self.open_interaction_id == interaction_id:  # 동일한 대화 세션이면
            self._client_commands().notify_interaction_open(
                interaction_id
            )  # tool call 받을 수 있음
        return interaction_id

    def _client_commands(self) -> ClientCommandBridge:
        """READY 이후 항상 존재하는 연결별 도구 브리지를 반환합니다."""
        client_commands = self.client_commands
        assert client_commands is not None
        return client_commands

    @staticmethod
    def _translate_transcript(transcript: AgentTranscript) -> ServerTextEvent:
        """에이전트 전사 조각을 방향에 맞는 v1 전사 이벤트로 바꿉니다."""
        payload = TranscriptPayload(
            text=transcript.text,
            finished=transcript.finished,
        )
        if transcript.source == "user":
            return InputAudioTranscriptEvent(
                type="input_audio.transcript",
                payload=payload,
            )
        return ResponseTranscriptEvent(
            type="response.transcript",
            payload=payload,
        )

    def _apply_close_decision(self, decision: _CloseConnection) -> None:
        """단계의 종료 결정을 연결 상태에 반영하고 필요한 로그만 남깁니다."""
        self.close_code = decision.close_code
        self.closed_reason = decision.closed_reason
        # error_code가 없는 종료는 클라이언트 요청 또는 정상 마감입니다.
        self.outcome = (
            "completed"
            if decision.error_code is None
            else _OUTCOME_BY_ERROR_CODE.get(decision.error_code, "internal_error")
        )
        if decision.error_code is not None:
            self._log_lifecycle(
                decision.log_level,
                error_code=decision.error_code,
                diagnostic_message=decision.diagnostic_message,
            )

    async def _cleanup(self) -> None:
        """기존 중첩 순서대로 연결별 자원과 레지스트리 슬롯을 정리합니다."""
        self.state = ConnectionState.CLOSING
        self._log_lifecycle(
            logging.INFO,
            error_code=_NO_ERROR,
        )

        try:
            if self.client_commands is not None:
                # 종료를 먼저 알려야 대기 중인 도구가 즉시 풀려 에이전트 정리를
                # 막지 않습니다. 아직 나가지 않은 tool.call도 함께 회수해,
                # 종료를 요청한 사용자에게 새 UI 명령이 나가지 않게 합니다.
                cancelled_tags = self.client_commands.close()
                if self.runtime is not None and cancelled_tags:
                    self.runtime.recall_queued_events(tags=cancelled_tags)

            if self.pending_receive is not None:
                # READY 루프까지 가지 못한 수신 작업도 반드시 회수합니다.
                self.pending_receive.cancel()
                await asyncio.gather(self.pending_receive, return_exceptions=True)
                self.pending_receive = None

            if self.agent_session is not None:
                try:
                    await self.agent_session.close()
                # 정리 경로는 어떤 예외에도 나머지 정리(종료 이벤트·슬롯 반환)를
                # 계속해야 하므로 시작 경로와 달리 넓게 잡습니다.
                except Exception:
                    self._log_lifecycle(
                        logging.ERROR,
                        error_code=_AGENT_SESSION_CLOSE_FAILED,
                        diagnostic_message="Agent session cleanup raised, continuing teardown.",
                        exc_info=True,
                    )

            # 에이전트 종료가 내보낸 마지막 출력(오디오·전사)까지 assistant.closed
            # 보다 먼저 큐에 들어가도록 펌프 완료를 기다립니다.
            if self.output_pump is not None:
                try:
                    async with asyncio.timeout(self.settings.shutdown_grace_seconds):
                        await asyncio.wait({self.output_pump})
                except TimeoutError:
                    self.output_pump.cancel()
                await asyncio.gather(self.output_pump, return_exceptions=True)

            flush_runtime = self.accepted and self.closed_reason is not None
            """ TODO: 논의 포인트 -> 사용자가 종료 요청을 보낼 때 모델이 말을 하고 있다면,
            그 출력을 전부 내보내고 종료할지 (정상 종료, 예외 종료에 따라 다른지)"""
            if self.runtime is not None and self.closed_reason is not None:
                try:
                    await self.runtime.send_event(
                        AssistantClosedEvent(
                            type="assistant.closed",
                            payload=AssistantClosePayload(reason=self.closed_reason),
                        )
                    )
                    await self.runtime.close(flush=True)
                except (SessionRuntimeFailure, RuntimeClosedError):
                    self.close_code = INTERNAL_ERROR_CLOSE_CODE
                    flush_runtime = False
                    # 여기까지 왔다면 종료 요청 자체는 정상이었지만
                    # `assistant.closed`가 클라이언트에 닿지 못했습니다.
                    # 결말을 "completed"로 두면 관측이 사실과 달라집니다.
                    self.outcome = "runtime_failed"
                    self._log_lifecycle(
                        logging.ERROR,
                        error_code=_SESSION_RUNTIME_FAILED,
                        diagnostic_message="Runtime failed while sending assistant.closed.",
                        exc_info=True,
                    )

            if self.runtime is not None and not flush_runtime:
                await self.runtime.close(flush=False)

            if self.should_close_connection:
                try:
                    await self.connection.close(code=self.close_code)
                except Exception:
                    self._log_lifecycle(
                        logging.WARNING,
                        error_code=_CONNECTION_CLOSE_FAILED,
                        diagnostic_message="Sending the WebSocket close frame failed.",
                        exc_info=True,
                    )
        finally:
            # 출력 펌프가 끝난 뒤라 마지막 전사·사용량까지 반영된 상태입니다.
            # 포트가 동기라 취소 지점이 없으므로, 아래 await보다 먼저 불러야
            # 종료 중 재취소가 나도 추적이 닫힙니다.
            self.telemetry.end_connection(outcome=self.outcome)
            try:
                # 정리 중 재취소돼도 독립 close 작업을 다시 호출해 중단 전환을 보장합니다.
                if self.runtime is not None:
                    with suppress(SessionRuntimeFailure):
                        await self.runtime.close(flush=False)
            finally:
                # 정리 중 재취소가 발생해도 레지스트리 슬롯 반환은 항상 보장합니다.
                if self.slot is not None:
                    await self.slot.release()

                self.state = ConnectionState.CLOSED
                self._log_lifecycle(
                    logging.INFO,
                    error_code=_NO_ERROR,
                )

    async def _receive(self) -> ClientTextEvent | ClientAudioChunk:
        """socket 입력을 기다리는 동안 runtime·에이전트 실패도 즉시 전달합니다."""
        runtime = self.runtime
        assert runtime is not None

        # 클라이언트의 다음 이벤트, writer 실패, Provider 스트림 중단 중
        # 먼저 도착하는 것을 수명주기에 전달합니다.
        # 준비 대기 중 시작한 수신이 남아 있으면 그것부터 이어받습니다.
        receive_task = self.pending_receive or asyncio.create_task(
            self.connection.receive(),
            name="cooking-assistant-socket-receive",
        )
        self.pending_receive = None
        # runtime 실패  , agent_session 실패
        failure_tasks: list[asyncio.Task[NoReturn]] = [
            asyncio.create_task(
                runtime.wait_for_failure(),
                name="cooking-assistant-runtime-failure",
            )
        ]
        if self.agent_session is not None:
            failure_tasks.append(
                asyncio.create_task(
                    self.agent_session.wait_for_failure(),
                    name="cooking-assistant-agent-failure",
                )
            )
        all_tasks: set[asyncio.Task[object]] = {receive_task, *failure_tasks}
        try:
            done, _ = await asyncio.wait(
                all_tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for failure_task in failure_tasks:
                if failure_task in done:
                    await failure_task
            return await receive_task
        finally:
            for task in all_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*all_tasks, return_exceptions=True)

    @staticmethod
    def _translate_client_context(client_context: ClientContext) -> ClientCookingContext:
        """공개 v1 모델을 transport 독립적인 도메인 문맥으로 복사합니다."""
        timer = client_context.timer
        domain_timer = (
            ClientTimerState(
                state=timer.state,
                remaining_ms=timer.remaining_ms,
            )
            if timer is not None
            else None
        )
        return ClientCookingContext(
            current_step_index=client_context.current_step_index,
            video_position_ms=client_context.video_position_ms,
            playback_state=client_context.playback_state,
            timer=domain_timer,
        )

    @staticmethod
    def _hash_user_id(user_id: str) -> str:
        """로그에서 원본 사용자 식별자를 복구하기 어렵게 줄입니다."""
        return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]

    def _log_lifecycle(
        self,
        level: int,
        *,
        error_code: str | None,
        diagnostic_message: str | None = None,
        exc_info: bool = False,
    ) -> None:
        """민감한 본문 없이 정해진 운영 필드만 로그에 추가합니다.

        `correlation_id`와 `user_id_hash`는 연결 문맥에 묶여 있어 여기서
        다시 넘기지 않습니다. 상태는 호출 시점마다 달라지므로 인자로 받습니다.
        """
        log_event(
            logger,
            level,
            _LIFECYCLE_EVENT,
            state=self.state.value,
            error_code=error_code,
            diagnostic_message=diagnostic_message,
            exc_info=exc_info,
        )


__all__ = [
    "AUTH_OR_PROTOCOL_CLOSE_CODE",
    "INTERNAL_ERROR_CLOSE_CODE",
    "MESSAGE_TOO_BIG_CLOSE_CODE",
    "NORMAL_CLOSE_CODE",
    "OVER_CAPACITY_CLOSE_CODE",
    "ConnectionLifecycleHandler",
    "ConnectionState",
]
