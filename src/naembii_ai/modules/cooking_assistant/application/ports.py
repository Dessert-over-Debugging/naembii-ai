"""요리비서 연결 수명주기가 의존하는 최소 포트를 정의합니다."""

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, NoReturn, Protocol, TypeAlias
from uuid import UUID

from naembii_ai.modules.cooking_assistant.api.v1.protocol import (
    AssistantAudioChunk,
    ClientAudioChunk,
    ClientTextEvent,
    ServerTextEvent,
)
from naembii_ai.modules.cooking_assistant.domain import (
    BootstrapContext,
    ClientCookingContext,
    PromptContext,
    VerifiedPrincipal,
)

# 에러 클래스 = 에러의 종류를 코드가 구분하기 위함 (문자열 비교 X)


class TokenVerificationError(Exception):
    """Access Token이 인증 정책을 통과하지 못했음을 나타냅니다."""


class SessionBootstrapError(Exception):
    """Backend가 요리 세션 문맥을 제공하지 못했음을 나타냅니다."""


class AgentSessionError(Exception):
    """에이전트 세션 어댑터가 요청을 수행하지 못했음을 나타냅니다.

    어댑터는 SDK·Provider 예외를 이 계층으로 변환해서 던지고,
    수명주기는 이 계층만 예상 실패로 처리합니다.
    """


class AgentSessionStartError(AgentSessionError):
    """에이전트 세션과 Provider 연결을 시작하지 못했음을 나타냅니다."""


class AgentSessionCloseError(AgentSessionError):
    """에이전트 세션 자원 정리가 완전히 끝나지 못했음을 나타냅니다."""


class AgentSessionStreamError(AgentSessionError):
    """시작된 에이전트 세션의 Provider 스트림이 중단되었음을 나타냅니다."""


class RealtimeConnection(Protocol):
    """수명주기에 필요한 v1 WebSocket 연결 동작만 노출합니다."""

    @property
    def authorization_header(self) -> str | None:
        """HTTP 101 전에 검증할 인증 헤더를 반환합니다."""
        ...

    async def accept(self) -> None:
        """검증이 끝난 연결을 수락합니다."""
        ...

    async def receive(self) -> ClientTextEvent | ClientAudioChunk:
        """검증된 v1 이벤트 또는 오디오 프레임을 받습니다."""
        ...

    async def send_event(self, event: ServerTextEvent) -> None:
        """검증된 v1 서버 이벤트를 보냅니다."""
        ...

    async def send_audio(self, chunk: AssistantAudioChunk) -> None:
        """검증된 v1 서버 오디오를 보냅니다."""
        ...

    async def close(self, code: int = 1000) -> None:
        """정해진 WebSocket 코드로 연결을 닫습니다."""
        ...


class AccessTokenVerifier(Protocol):
    """Access Token을 검증해 신뢰 가능한 사용자 주체를 반환합니다."""

    async def verify(self, authorization_header: str) -> VerifiedPrincipal:
        """서명과 필수 claim을 검증하고 주체를 반환합니다."""
        ...


class SessionBootstrap(Protocol):
    """Backend를 통해 제품 세션과 공식 레시피 문맥을 조회합니다."""

    # 메모리에 들고 있어야함 (세션이 살아있는 동안)
    # 메모리 저장 로직은 세션 런타임에 존재
    async def bootstrap(
        self,
        *,
        cooking_session_id: str,
        verified_user_id: str,
        correlation_id: str,
    ) -> BootstrapContext:
        """검증된 사용자 기준으로 제품 세션 문맥을 반환합니다."""
        ...


@dataclass(frozen=True, slots=True)
class AgentTranscript:
    """에이전트 세션이 전달하는 음성 전사 조각입니다.

    SDK 타입이 application 경계를 넘지 않도록 어댑터가 이 형태로 변환합니다.
    """

    # user = 사용자 발화 전사, assistant = AI 음성 응답 전사
    source: Literal["user", "assistant"]
    text: str
    finished: bool
    # 어댑터의 전사 가드가 유출 의심 조각을 차단하고 이 빈 완료 신호로
    # 대체했음을 나타냅니다. 관측 어댑터는 이 표식으로 가드 발동 사실을
    # metadata에 남깁니다(기록된 전사는 지우지 않습니다 — 사용자 결정).
    # 공개 WebSocket 이벤트에는 이 필드가 실리지 않습니다 — 클라이언트는
    # 빈 완료 신호만 받습니다.

    # False이면 가드가 이 조각을 대체하지 않았다는 뜻(검사 통과 또는 가드
    # 꺼짐). 그대로 client 전송
    sanitized: bool = False


@dataclass(frozen=True, slots=True)
class AgentAudioChunk:
    """에이전트 음성 응답의 raw PCM 조각입니다.

    어댑터가 계약된 출력 형식(24kHz PCM_S16LE)임을 검증한 뒤에만 내보냅니다.
    """

    data: bytes


@dataclass(frozen=True, slots=True)
class AgentTurnStarted:
    """에이전트가 한 응답 턴의 출력을 시작했음을 알립니다."""


@dataclass(frozen=True, slots=True)
class AgentTurnCompleted:
    """현재 응답 턴의 출력이 정상적으로 끝났음을 알립니다."""


@dataclass(frozen=True, slots=True)
class AgentTurnInterrupted:
    """현재 응답 턴이 사용자 발화로 중단되었음을 알립니다.

    계약상 중단된 interaction에는 종단 이벤트를 보내지 않고 남은 출력을
    폐기해야 하므로 정상 완료와 별도 신호로 구분합니다.

    TODO: client와 합의를 통해 Queue 비우기
    """


@dataclass(frozen=True, slots=True)
class AgentTokenUsage:
    """Provider가 보고한 토큰 사용량 스냅샷입니다.

    ADK는 live 경로에서 사용량을 span에 남기지 않으므로(그 계측은 일반
    요청/응답 경로 전용입니다) 어댑터가 이벤트에서 직접 꺼내 이 형태로
    전달합니다. SDK 타입이 경계를 넘지 않게 스칼라만 담습니다.

    Live가 보내는 값이 누적치인지 증분인지 문서로 확정되지 않아, 여기서는
    해석하지 않고 관측한 그대로 옮깁니다. 합산 규칙은 소비하는 쪽이 정합니다.
    """

    prompt_tokens: int | None
    response_tokens: int | None
    total_tokens: int | None
    cached_tokens: int | None
    thoughts_tokens: int | None
    tool_use_prompt_tokens: int | None
    # 모달리티별 분해입니다. 음성은 단가가 달라 합쳐 두면 비용을 못 나눕니다.
    prompt_tokens_by_modality: Mapping[str, int]
    response_tokens_by_modality: Mapping[str, int]


# 어댑터가 도착 순서 그대로 하나의 스트림으로 내보내는 에이전트 출력입니다.
# 오디오·전사·턴 경계의 상대 순서가 공개 이벤트 순서 보장의 근거입니다.
AgentOutput: TypeAlias = (
    AgentTranscript
    | AgentAudioChunk
    | AgentTurnStarted
    | AgentTurnCompleted
    | AgentTurnInterrupted
    | AgentTokenUsage
)


class AgentSession(Protocol):
    """시작된 에이전트 세션의 최소 수명주기 동작입니다."""

    def outputs(self) -> AsyncIterator[AgentOutput]:
        """세션이 끝날 때까지 출력 조각을 도착 순서대로 내보냅니다."""
        ...

    def send_audio_chunk(self, data: bytes) -> None:
        """검증된 사용자 오디오 한 조각을 Provider 입력으로 전달합니다.

        입력 큐가 가득 차면 세션 실패로 기록되어 wait_for_failure로
        전파되며, 이 호출 자체는 예외를 던지지 않습니다.

        실패는 _receive의 3가지 경우가 잡는 것.
        """
        ...

    def update_client_context(self, context: ClientCookingContext) -> None:
        """발화 시점의 클라이언트 진행 상태를 모델 대화에 반영합니다.

        계약상 각 발화는 최신 진행 상태를 기준으로 하지만, 시스템 프롬프트는
        연결 시점에 고정되므로 이후 변화는 이 경로로만 모델에 도달합니다.

        `send_audio_chunk`와 같은 fire-and-forget입니다. 큐에 넣기만 하고 Provider
        수신은 확인하지 않으며, 입력 큐가 가득 차면 세션 실패로 기록되어
        wait_for_failure로 전파됩니다(이 호출 자체는 예외를 던지지 않습니다).
        """
        ...

    def start_user_activity(self) -> None:
        """클라이언트 VAD의 발화 시작 신호를 Provider에 전달합니다."""
        ...

    def end_user_activity(self) -> None:
        """클라이언트 VAD의 발화 종료 신호를 Provider에 전달합니다."""
        ...

    async def wait_for_failure(self) -> NoReturn:
        """세션이 계속될 수 없을 때까지 기다린 뒤 typed 오류를 냅니다.

        수명주기는 이 대기를 클라이언트 입력과 함께 race시켜, 죽은
        Provider 연결이 READY 상태로 남지 않게 합니다.
        """
        ...

    async def close(self) -> None:
        """에이전트 세션과 연결된 자원을 정리합니다."""
        ...


@dataclass(frozen=True, slots=True)
class ClientCommandSpec:
    """모델에 노출할 클라이언트 UI 명령 하나의 정의입니다.

    전송 버전과 SDK 어느 쪽에도 의존하지 않는 값이라, 공개 계약(api/v1)에서
    만들어 조립 시점에 어댑터로 주입합니다.
    """

    # 공개 계약의 명령 이름을 그대로 씁니다(예: player.seek).
    name: str
    # 모델이 언제 이 명령을 쓸지 판단하는 근거입니다.
    # ADK에 넘겨줄 함수 설명
    description: str
    # 인자 JSON Schema이며, 인자가 없는 명령은 None입니다.
    parameters_json_schema: Mapping[str, Any] | None


class ClientCommandExecutor(Protocol):
    """모델이 요청한 UI 명령을 클라이언트에 위임하고 결과를 받습니다."""

    def observe_pending_calls(self, call_ids: Sequence[str]) -> None:
        """어댑터가 함수 호출을 관측한 시점을 명령의 인과 기준으로 등록합니다.

        도구 코루틴은 이보다 늦게 실행되므로(런타임이 관측 뒤에 태스크를
        만듭니다), 실행 시점에 발화 세대를 읽으면 끼어들기를 지나친 옛 턴의
        호출을 새 호출로 오인합니다. 반드시 await 없이 즉시 등록해야 관측
        순서가 그대로 인과 순서가 됩니다.
        """
        ...

    async def execute(
        self,
        *,
        call_id: str | None,
        name: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """명령을 클라이언트에 보내고 결과를 모델이 읽을 형태로 반환합니다.

        arguments는 모델이 만든 신뢰할 수 없는 입력이며 구현이 검증합니다.
        (ex. 밀리초 , 음수 단계, ...)
        예외를 던지지 않고 실패도 결과 값으로 표현합니다.
        """
        ...


class AgentSessionFactory(Protocol):
    """검증된 주체와 프롬프트 문맥으로 에이전트 세션을 시작합니다."""

    async def start(
        self,
        *,
        principal: VerifiedPrincipal,
        prompt_context: PromptContext,
        client_commands: ClientCommandExecutor,
    ) -> AgentSession:
        """연결별로 격리된 에이전트 세션을 반환합니다.

        principal은 토큰 검증을 통과한 서버측 신뢰 문맥입니다.
        모델이나 클라이언트가 제시한 식별자를 여기로 전달하면 안 됩니다.
        client_commands도 연결별 객체라 세션 간에 공유하면 안 됩니다.
        """
        ...


# 연결 하나가 어떻게 끝났는지를 추적 화면에 남기는 값입니다. 로그의
# error_code보다 거칠게 묶어, 실패 유형별로 세션을 모아 볼 수 있게 합니다.
#
# 기준은 **클라이언트가 겪은 결말**이지 서버 내부 정리의 건강 상태가
# 아닙니다. 예를 들어 에이전트 세션 정리가 실패해도 클라이언트가 종료
# 이벤트를 정상으로 받았다면 결말은 그대로입니다(그 실패는 구조화 로그가
# 이미 ERROR로 남깁니다). 반대로 종료 이벤트를 보내지 못했다면 사용자가
# 겪은 일이 달라지므로 결말도 실패로 바뀝니다.
ConnectionOutcome: TypeAlias = Literal[
    "completed",
    "client_disconnected",
    "protocol_violation",
    "agent_failed",
    "runtime_failed",
    "cancelled",
    "internal_error",
]

# 응답 턴 하나의 결말입니다. 중단된 턴은 계약상 종단 이벤트 없이 폐기되므로
# 완료와 반드시 구분해서 남깁니다.
InteractionOutcome: TypeAlias = Literal["completed", "interrupted"]


class CookingAssistantTelemetry(Protocol):
    """요리 세션의 발화 단위 관측을 외부 추적으로 내보냅니다.

    Langfuse 같은 SDK 타입은 이 경계를 넘지 않습니다. 추적이 꺼진 배포에는
    아무것도 하지 않는 구현을 주입하므로, 호출부는 추적 가능 여부를 신경 쓰지
    않습니다.

    **연결마다 새 인스턴스여야 합니다.** 메서드에 연결 식별자가 없고 "지금
    열려 있는 발화"를 구현이 기억하므로, 하나를 공유하면 동시 접속자의 기록이
    서로 섞입니다. 그래서 수명주기는 인스턴스가 아니라 팩토리를 주입받습니다.

    **모든 메서드는 동기이고 실패하지 않아야 합니다.** 동기인 것이 안전의
    근거입니다. 소켓 수신 루프와 출력 펌프가 서로 다른 태스크에서 같은
    인스턴스를 부르는데, 메서드 안에 await가 없어야 그 사이에 다른 태스크가
    끼어들지 못합니다. 구현에 네트워크 호출이나 flush를 넣으면 이 근거가
    깨지고 음성 루프까지 막힙니다.
    """

    def begin_connection(
        self,
        *,
        cooking_session_id: str,
        user_id: str,
        recipe_title: str,
        total_steps: int,
    ) -> None:
        """한 WebSocket 연결에 해당하는 추적을 엽니다.

        식별자는 검증된 원본을 그대로 받고, 되돌리기 어려운 값으로 바꾸는
        책임은 구현에 있습니다. 원본이 외부로 나가면 안 됩니다.
        """
        ...

    def begin_utterance(self, *, step_index: int, turn_number: int) -> None:
        """사용자 발화 하나가 시작됐음을 알립니다.

        입력 전사는 응답 턴 없이도 도착하고, 끼어들기에서는 이 시점이 Provider
        신호보다 앞섭니다. 그래서 사용자 전사는 응답이 아니라 이 경계에
        묶입니다.
        """
        ...

    def begin_interaction(self, *, interaction_id: UUID) -> None:
        """응답 턴 하나에 해당하는 generation을 엽니다.

        단계 번호는 인자로 받지 않습니다. 이 호출은 출력 펌프에서 일어나는데
        (출력 펌프에서 일어난다는 것 : ai server -> client인데, 그 시점의
        최신 상태는 다음 유저의 입력일 수 있음)
        그 시점의 최신 진행 상태는 이미 다음 발화의 것일 수 있어, 응답이
        답하는 발화가 열릴 때 기록해 둔 값을 씁니다.
        """
        ...

    def record_transcript(self, transcript: AgentTranscript) -> None:
        """전사 조각을 방향에 맞는 경계에 누적합니다.

        `finished`가 필요한 이유는 어댑터가 델타를 이미 보냈을 때만 최종
        텍스트를 비우기 때문입니다.
        (NOTE:델타 : "안녕" , "하세요" , "안녕하세요" 이런식으로 나눠서 오는 것)


        델타 없이 최종만 오는 발화에서는 전문이
        그대로 실려 오므로, 둘을 구분하지 않으면 그 발화를 통째로 잃습니다.

        한계: 전사에는 어느 발화의 것인지를 밝히는 상관 값이 없습니다.
        Provider가 발화 N의 전사를 클라이언트가 발화 N+1을 여는 시점보다
        늦게 보내면 그 조각은 N+1에 기록됩니다. 지금 가진 데이터로는 구분할
        방법이 없어 감수하며, Provider가 상관 값을 주면 그때 해소합니다.
        (개발의도: 음성과 전사 내용이 동시에 도착 + 전사 내용이 음성보다
        길이가 짧으므로 높은 확률로 먼저 도착)
        """
        ...

    def record_token_usage(self, usage: AgentTokenUsage) -> None:
        """열려 있는 응답 턴에 사용량을 기록합니다.

        Provider가 보내는 값은 이번 턴이 쓴 양이 아니라 지금 세션에 들어 있는
        문맥의 크기입니다(실측). 그대로 더하면 같은 대화 이력을 턴마다 다시
        세게 되므로, 해석은 전부 구현 안에 둡니다.
        """
        ...

    def record_tool_call(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any],
        result: Mapping[str, Any],
        interaction_id: UUID | None,
        duration_seconds: float,
    ) -> None:
        """끝난 UI 명령 하나를 그 명령을 낸 응답 아래에 남깁니다.

        `interaction_id`는 명령이 실제로 나간 응답이며, 발행 전에 거절된
        호출은 `None`입니다. "지금 열려 있는 응답"을 대신 쓰면 안 됩니다.
        명령은 클라이언트 왕복을 기다리는 사이에 끼어들기가 나면 다음 턴이
        열린 뒤에 끝나고, 그러면 남의 응답에 붙습니다.

        시작과 끝을 나누지 않고 끝난 뒤 한 번만 부릅니다. 명령 실행은
        클라이언트 왕복이라 await를 사이에 두는데, 그 구간을 포트 호출 두 개로
        감싸면 사이에 다른 태스크가 끼어들어 "지금 실행 중인 도구" 상태가
        깨집니다. 대신 걸린 시간을 값으로 받습니다.

        `arguments`는 모델이 만든 신뢰할 수 없는 값이고 계약 검증을 통과하기
        전일 수도 있습니다(그 실패 자체가 기록할 가치가 있습니다). 구현이
        크기를 제한해야 합니다.

        `result`는 모델에게 돌려준 값 그대로입니다. 무엇을 묻고 무엇을
        받았는지가 한 쌍으로 남아야 나중에 원인을 짚을 수 있습니다.
        """
        ...

    def end_interaction(self, *, outcome: InteractionOutcome) -> None:
        """열려 있는 응답 턴을 결과와 함께 닫습니다."""
        ...

    def end_connection(self, *, outcome: ConnectionOutcome) -> None:
        """연결 추적을 닫고 남은 발화도 함께 정리합니다."""
        ...


class CookingAssistantTelemetryFactory(Protocol):
    """연결마다 격리된 관측 인스턴스를 만듭니다."""

    def __call__(self) -> CookingAssistantTelemetry:
        """이 연결만 사용할 새 관측 인스턴스를 반환합니다."""
        ...


class NullCookingAssistantTelemetry:
    """추적을 쓰지 않는 배포가 주입하는 아무 일도 하지 않는 구현입니다.

    호출부가 `if telemetry is not None`을 반복하지 않게 해서, 관측 배선이
    수명주기 코드의 분기를 늘리지 않도록 합니다.
    """

    def begin_connection(
        self,
        *,
        cooking_session_id: str,
        user_id: str,
        recipe_title: str,
        total_steps: int,
    ) -> None:
        """아무것도 하지 않습니다."""

    def begin_utterance(self, *, step_index: int, turn_number: int) -> None:
        """아무것도 하지 않습니다."""

    def begin_interaction(self, *, interaction_id: UUID) -> None:
        """아무것도 하지 않습니다."""

    def record_transcript(self, transcript: AgentTranscript) -> None:
        """아무것도 하지 않습니다."""

    def record_token_usage(self, usage: AgentTokenUsage) -> None:
        """아무것도 하지 않습니다."""

    def record_tool_call(
        self,
        *,
        name: str,
        arguments: Mapping[str, Any],
        result: Mapping[str, Any],
        interaction_id: UUID | None,
        duration_seconds: float,
    ) -> None:
        """아무것도 하지 않습니다."""

    def end_interaction(self, *, outcome: InteractionOutcome) -> None:
        """아무것도 하지 않습니다."""

    def end_connection(self, *, outcome: ConnectionOutcome) -> None:
        """아무것도 하지 않습니다."""


__all__ = [
    "AccessTokenVerifier",
    "AgentAudioChunk",
    "AgentOutput",
    "AgentSession",
    "AgentSessionCloseError",
    "AgentSessionError",
    "AgentSessionFactory",
    "AgentSessionStartError",
    "AgentSessionStreamError",
    "AgentTokenUsage",
    "AgentTranscript",
    "AgentTurnCompleted",
    "AgentTurnInterrupted",
    "AgentTurnStarted",
    "ClientCommandExecutor",
    "ClientCommandSpec",
    "ConnectionOutcome",
    "CookingAssistantTelemetry",
    "CookingAssistantTelemetryFactory",
    "InteractionOutcome",
    "NullCookingAssistantTelemetry",
    "RealtimeConnection",
    "SessionBootstrap",
    "SessionBootstrapError",
    "TokenVerificationError",
]
