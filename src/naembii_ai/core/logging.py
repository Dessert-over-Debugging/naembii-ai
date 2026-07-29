"""서비스 전체가 공유하는 구조화(JSON) 로깅 기반입니다.

배포 환경이 stdout을 그대로 수집하므로 한 줄 JSON으로 렌더링합니다.
연결마다 반복되는 식별자는 contextvars로 묶어 호출부가 매번 넘기지 않게 하고,
민감한 값과 예외 메시지는 렌더링 직전에 제거합니다.

여기에는 로그를 남기는 기계장치만 둡니다. 특정 기능의 상태 이름이나
오류 코드 같은 정책은 해당 모듈이 소유합니다.
"""

import logging
import sys
from collections.abc import Generator
from contextlib import contextmanager
from types import TracebackType
from typing import Any, TypeAlias

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

from naembii_ai.config import AppEnvironment, ObservabilitySettings

# 로그 필드로 허용하는 값의 종류입니다. 임의 객체를 넣으면 직렬화 시점에
# 예상 못 한 내용이 딸려 나갈 수 있어 스칼라로 제한합니다.
LogScalar: TypeAlias = str | int | float | bool | None

BoundLogger: TypeAlias = structlog.stdlib.BoundLogger

# 값이 비밀이거나 원문 콘텐츠일 가능성이 높은 키 조각입니다.
# 부분 일치로 판정하므로 새 필드가 생겨도 기본적으로 걸러집니다.
_SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "authorization",
    "token",
    "secret",
    "password",
    "api_key",
    "apikey",
    "credential",
    "prompt",
    "transcript",
    "audio",
    "content",
)

# 위 조각과 겹치지만 값 자체는 안전한(개수·식별자·불리언) 키입니다.
_SENSITIVE_KEY_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "prompt_token_count",
        "response_token_count",
        "candidates_token_count",
        "total_token_count",
        "cached_content_token_count",
        "thoughts_token_count",
        "tool_use_prompt_token_count",
        "transcript_chars",
        "transcript_truncated",
        "audio_chunk_count",
        "audio_bytes",
        "token_type_claim",
    }
)

_REDACTED = "[REDACTED]"

# 한 필드가 로그 한 줄을 뒤덮지 않도록 거는 상한입니다.
_MAX_VALUE_CHARS = 512
# traceback에서 보존하는 프레임 수입니다. 최근 프레임일수록 원인에 가깝습니다.
_MAX_EXCEPTION_FRAMES = 8
# 예외 원인 사슬(`raise ... from ...`)을 따라가는 최대 깊이입니다.
_MAX_EXCEPTION_CAUSES = 4
# 중첩된 값(예외 요약 등)을 훑어 들어가는 최대 깊이입니다.
_MAX_NESTING_DEPTH = 3

# 구조화 로그가 자체적으로 채우는 필드라 호출부의 값으로 덮이면 안 됩니다.
_RESERVED_FIELDS: frozenset[str] = frozenset({"event", "level", "logger", "timestamp"})

# LogRecord가 원래 갖는 속성 이름입니다. 이 목록에 없는 속성이 호출부가
# `extra=`로 넘긴 값입니다. 포맷터가 덧붙이는 두 개도 함께 제외합니다.
_STOCK_RECORD_KEYS: frozenset[str] = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime"}

# DEBUG/INFO에서 원본 오디오·전사·세션 재개 핸들을 그대로 출력하는 의존성입니다.
# 서비스 로그 레벨과 무관하게 dependency_log_level 상한을 강제합니다.
# 환경마다 달라질 값이 아니라 이식 가능한 가드레일이라 코드가 소유합니다.
SENSITIVE_DEPENDENCY_LOGGERS: tuple[str, ...] = (
    "google_adk",
    "google_genai",
    "websockets",
)

# 서드파티 로그 본문을 대신하는 문구입니다. 본문에는 오디오·전사·예외 repr이
# 그대로 실릴 수 있고 서식과 데이터를 구분할 수 없어, 통째로 버립니다.
# 예: "failed to send 사용자가 말한 원본 전사 with handle resume-secret" 같은
# 로그가 그대로 외부로 나가는 것을 막습니다.
_FOREIGN_MESSAGE_WITHHELD = "<foreign log body withheld>"

# 로그를 우리 것으로 신뢰하는 로거 이름의 뿌리입니다.
_OWN_LOGGER_ROOT = "naembii_ai"

# 진단 정보를 그대로 남기는 환경입니다. 개발자 자기 기계에서 로그가 끝나고
# 외부 수집기로 가지 않으므로, 서드파티 본문과 예외 메시지를 살려 원인을
# 바로 볼 수 있게 합니다. 배포 환경은 반대로 안전한지 판정할 수 없는 값을
# 남기지 않습니다.
#
# `LOCAL`만 넣습니다. 나머지는 이름이 무엇이든 배포될 수 있는 값이고
# (`NAEMBII_AI_ENVIRONMENT`로 외부에서 정해집니다), `test`라는 이름의 공용
# 배포가 생기면 그 로그가 수집기로 갑니다. 자세한 로그가 필요한 테스트는
# `LOCAL`을 명시적으로 넘깁니다.
#
# 이 모드에서는 키 기반 redaction이 방어선이 되지 못한다는 점을 알고
# 있어야 합니다. 비밀이 본문 문자열(`event`)이나 예외 메시지 안에 들어 있으면
# 키 이름으로 걸러낼 수 없습니다. 로컬 화면에 그친다는 전제로만 성립합니다.
_VERBOSE_ENVIRONMENTS: frozenset[AppEnvironment] = frozenset({AppEnvironment.LOCAL})

# 연결 문맥에서 우리가 직접 바인딩하는 필드입니다. 레코드가 아니라
# contextvars에서 오므로 서드파티 로그에도 그대로 실어야 어떤 연결에서 난
# 실패인지 알 수 있습니다.
_TRUSTED_CONTEXT_FIELDS: frozenset[str] = frozenset(
    {"capability", "correlation_id", "user_id_hash"}
)

# 서드파티 레코드에서 남기는 필드입니다. 값을 우리가 채웠거나 레코드
# 메타데이터라서 본문이 섞이지 않는 것만 둡니다. `exc_info`는 우리 요약
# 프로세서가 메시지 없는 형태로 다시 만듭니다.
_FOREIGN_KEPT_FIELDS: frozenset[str] = (
    frozenset({"level", "logger", "timestamp", "exc_info", "_record", "_from_structlog"})
    | _TRUSTED_CONTEXT_FIELDS
)

# uvicorn 액세스 로그는 클라이언트 IP와 요청 경로를 담습니다. 안전한 요청
# 로거를 따로 두기 전까지는 어떤 실행 경로에서도 남기지 않습니다.

# NOTE:7.27(월)) 기준 AWS 배포가 보안 레이어를 고려하지 않기 때문, 이후 실 배포에는 변경 필요
_ACCESS_LOGGER_NAME = "uvicorn.access"

# uvicorn이 자체 dictConfig로 붙인 평문 핸들러입니다. 이 로거들은 기본적으로
# 상위로 전파하지 않아, 비워서 우리 JSON 핸들러로 흘려보내야 합니다.
_SERVER_LOGGER_NAMES: tuple[str, ...] = ("uvicorn", "uvicorn.error", _ACCESS_LOGGER_NAME)


def _is_sensitive_key(key: str) -> bool:
    """키 이름만 보고 값을 지워야 하는지 판정합니다."""
    lowered = key.lower()
    if lowered in _SENSITIVE_KEY_EXCEPTIONS:
        return False
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact_value(key: str, value: object, depth: int = 0) -> object:
    """값 하나를 로그에 남겨도 되는 형태로 바꿉니다.

    예외 요약처럼 중첩 구조로 들어오는 값이 있어 사전·목록은 안쪽까지
    같은 규칙으로 훑습니다. 깊이는 제한해 순환·과대 구조를 막습니다.
    """
    if _is_sensitive_key(key):
        return _REDACTED
    if isinstance(value, bytes | bytearray | memoryview):
        # 오디오·바이너리 원문은 길이만 남깁니다.
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, str) and len(value) > _MAX_VALUE_CHARS:
        return value[:_MAX_VALUE_CHARS] + "…(truncated)"
    if isinstance(value, str | int | float | bool | None):
        return value
    if depth < _MAX_NESTING_DEPTH:
        if isinstance(value, dict):
            return {
                str(nested_key): _redact_value(str(nested_key), nested_value, depth + 1)
                for nested_key, nested_value in value.items()
            }
        if isinstance(value, list | tuple):
            return [_redact_value(key, item, depth + 1) for item in value]
    # 그 밖의 값은 내용 대신 타입만 남깁니다.
    return f"<{type(value).__name__}>"


def _redact_processor(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """렌더링 직전에 모든 필드를 안전한 값으로 바꿉니다."""
    return {key: _redact_value(key, value) for key, value in event_dict.items()}


def _summarize_exception(
    exc_type: type[BaseException] | None,
    exc_value: BaseException | None,
    traceback: TracebackType | None,
    *,
    include_message: bool,
) -> dict[str, Any] | None:
    """예외 요약을 만듭니다.

    배포 환경에서는 메시지를 뺍니다. SDK 예외 메시지에는 응답이나 요청
    일부가 섞여 들어올 수 있고, 안전한지 판정할 방법이 없기 때문입니다.
    타입과 발생 위치만으로도 어디서 무엇이 깨졌는지는 알 수 있습니다.

    로컬·테스트에서는 메시지가 원인 파악의 핵심이라 그대로 남깁니다.
    """
    if exc_type is None:
        return None
    frames: list[dict[str, Any]] = []
    current = traceback
    while current is not None:
        frames.append(
            {
                "file": current.tb_frame.f_code.co_filename,
                "func": current.tb_frame.f_code.co_name,
                "line": current.tb_lineno,
            }
        )
        current = current.tb_next
    causes: list[dict[str, Any]] = []
    cause: BaseException | None = exc_value
    for _ in range(_MAX_EXCEPTION_CAUSES):
        if cause is None:
            break
        nested = cause.__cause__ or cause.__context__
        if nested is None:
            break
        # 실제 원인은 사슬 안쪽에 있는 경우가 많아, 자세한 모드에서는 안쪽
        # 메시지까지 남겨야 로컬에서 원인을 바로 짚을 수 있습니다.
        entry: dict[str, Any] = {"type": type(nested).__name__}
        if include_message:
            entry["message"] = str(nested)
        causes.append(entry)
        cause = nested
    summary: dict[str, Any] = {
        "type": exc_type.__name__,
        "module": getattr(exc_type, "__module__", "builtins"),
        # 최근 프레임이 원인에 가까우므로 뒤에서부터 남깁니다.
        "frames": frames[-_MAX_EXCEPTION_FRAMES:],
    }
    if causes:
        summary["causes"] = causes
    if include_message and exc_value is not None:
        summary["message"] = str(exc_value)
    return summary


def _build_exception_processor(*, include_message: bool) -> Processor:
    """표준 exc_info를 구조화된 요약으로 바꾸는 프로세서를 만듭니다."""

    def summarize(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
        exc_info = event_dict.pop("exc_info", None)
        if not exc_info:
            return event_dict
        if exc_info is True:
            exc_type, exc_value, traceback = sys.exc_info()
        elif isinstance(exc_info, BaseException):
            exc_type, exc_value, traceback = (
                type(exc_info),
                exc_info,
                exc_info.__traceback__,
            )
        elif isinstance(exc_info, tuple) and len(exc_info) == 3:
            exc_type, exc_value, traceback = exc_info
        else:
            return event_dict
        summary = _summarize_exception(
            exc_type, exc_value, traceback, include_message=include_message
        )
        if summary is not None:
            event_dict["exception"] = summary
        return event_dict

    return summarize


def _drop_rendered_traceback(
    _logger: WrappedLogger, _method: str, event_dict: EventDict
) -> EventDict:
    """이미 문자열로 렌더링된 traceback을 버립니다.

    문자열 traceback에는 예외 메시지가 그대로 들어 있으므로,
    `_safe_exception_processor`가 만드는 요약만 남깁니다.
    """
    if isinstance(event_dict.get("exception"), str):
        del event_dict["exception"]
    event_dict.pop("stack", None)
    return event_dict


def _is_own_logger(logger_name: str) -> bool:
    """이 저장소의 코드가 남긴 로그인지 이름으로 판정합니다."""
    return logger_name == _OWN_LOGGER_ROOT or logger_name.startswith(f"{_OWN_LOGGER_ROOT}.")


def _build_extra_adder(*, include_foreign: bool) -> Processor:
    """레코드의 `extra=`를 로그 필드로 올리는 프로세서를 만듭니다.

    structlog의 `ExtraAdder`를 쓰지 않는 이유가 있습니다. 그것은 모든 레코드의
    extra를 무조건 병합해서, 서드파티가 `extra={"logger": ...}`나
    `extra={"_record": ...}`를 넘기면 우리가 채운 신뢰 필드와 판정 근거 자체를
    덮어씁니다. 여기서는 진짜 레코드로 먼저 판정합니다.
    """

    def add_extras(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
        record = event_dict.get("_record")
        if record is None:
            return event_dict
        if not include_foreign and not _is_own_logger(getattr(record, "name", "")):
            return event_dict
        for key, value in record.__dict__.items():
            if key not in _STOCK_RECORD_KEYS and key not in event_dict:
                event_dict[key] = value
        return event_dict

    return add_extras


def _build_foreign_sanitizer(*, keep_bodies: bool) -> Processor:
    """우리 패키지 밖에서 온 로그의 본문을 어떻게 다룰지 정합니다.

    라이브러리는 값을 메시지에 직접 끼워 넣습니다. `%s` 서식이면 인자만
    떼어낼 수 있지만, f-string으로 이미 완성해 넘기는 경우(예: `httpcore`가
    `f"{name} {args}"`로 예외 repr까지 담아 debug로 보냅니다)는 서식과
    데이터를 구분할 방법이 없습니다. 그래서 배포 환경에서는 본문이 안전한지
    판정하려 들지 않고, 남길 필드를 정해 놓고 나머지를 버립니다.

    로컬·테스트는 개발자 자기 화면이고 로그가 나가는 곳이 없으므로, 원인을
    바로 볼 수 있도록 본문을 그대로 둡니다.
    """

    def sanitize(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
        record = event_dict.get("_record")
        if record is None:
            return event_dict
        if keep_bodies or _is_own_logger(getattr(record, "name", "")):
            # 포맷터가 덧붙인 중복 필드만 제거하고 나머지는 그대로 둡니다.
            event_dict.pop("message", None)
            event_dict.pop("asctime", None)
            return event_dict
        # 남길 것을 정해 놓고 나머지를 버립니다. 본문(`event`)과 서드파티
        # extra는 여기서 사라지고, 연결 문맥과 예외 요약 재료는 살아남습니다.
        kept: EventDict = {
            key: value for key, value in event_dict.items() if key in _FOREIGN_KEPT_FIELDS
        }
        kept["event"] = _FOREIGN_MESSAGE_WITHHELD
        return kept

    return sanitize


_SHARED_PROCESSORS: tuple[Any, ...] = (
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
)


def configure_logging(
    settings: ObservabilitySettings,
    *,
    environment: AppEnvironment,
) -> None:
    """프로세스 전체 로깅을 한 줄 JSON 출력으로 구성합니다.

    환경에 따라 진단 정보의 자세함이 달라집니다. 배포 환경은 로그가 계정
    밖 수집기로 흘러가므로 안전한지 판정할 수 없는 값을 남기지 않고,
    로컬·테스트는 개발자 화면에서 끝나므로 원인을 바로 볼 수 있게 남깁니다.

    두 번 이상 호출해도 핸들러가 중복되지 않습니다.
    """
    verbose = environment in _VERBOSE_ENVIRONMENTS

    structlog.configure(
        processors=[
            *_SHARED_PROCESSORS,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        # 표준 logging으로 들어온 레코드에도 같은 필드를 채웁니다.
        # ExtraAdder가 없으면 기존 호출부의 extra가 그대로 사라집니다.
        foreign_pre_chain=[
            *_SHARED_PROCESSORS,
            _build_extra_adder(include_foreign=verbose),
            _build_foreign_sanitizer(keep_bodies=verbose),
        ],
        processors=[
            _drop_rendered_traceback,
            _build_exception_processor(include_message=verbose),
            _redact_processor,
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    root = logging.getLogger()
    # 루트 핸들러를 전부 비웁니다. 남겨 두면 그 핸들러가 원본 레코드를 그대로
    # 포맷해, 우리가 sanitize한 사본과 별개로 보간된 본문과 traceback을
    # 다시 내보냅니다. 이 프로세스의 로그 출구는 아래 핸들러 하나뿐이어야
    # 합니다. (테스트는 conftest의 isolated_logging fixture로 되돌립니다.)
    root.handlers.clear()
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(formatter)
    root.addHandler(handler)
    root.setLevel(settings.log_level.value)

    for dependency_logger_name in SENSITIVE_DEPENDENCY_LOGGERS:
        logging.getLogger(dependency_logger_name).setLevel(settings.dependency_log_level.value)

    # uvicorn은 실행 방식에 따라(`--factory`로 띄우면 우리 팩토리보다 먼저)
    # 자체 평문 핸들러를 붙이고 전파를 끕니다. 어느 경로로 띄우든 같은 JSON
    # 출력만 남도록 여기서 되돌립니다.
    for server_logger_name in _SERVER_LOGGER_NAMES:
        server_logger = logging.getLogger(server_logger_name)
        server_logger.handlers.clear()
        server_logger.propagate = True
        # uvicorn의 기본 설정은 이 로거들을 INFO로 고정합니다. 전파된 레코드는
        # 루트 레벨로 다시 걸러지지 않으므로, NOTSET으로 돌려 설정한 서비스
        # 레벨을 그대로 따르게 합니다.
        server_logger.setLevel(logging.NOTSET)
    # 액세스 로그는 요청마다 클라이언트 IP와 경로를 남기므로 올라오지 않게 합니다.
    logging.getLogger(_ACCESS_LOGGER_NAME).setLevel(logging.WARNING)


def get_logger(name: str) -> BoundLogger:
    """모듈 이름을 붙인 구조화 로거를 돌려줍니다."""
    logger: BoundLogger = structlog.stdlib.get_logger(name)
    return logger


def bind_log_context(**fields: LogScalar) -> None:
    """현재 실행 문맥에 이후 모든 로그가 함께 남길 필드를 더합니다.

    `asyncio.create_task()`는 생성 시점의 문맥을 복사하므로, 자식 태스크를
    만들기 전에 바인딩해야 그 태스크의 로그에도 값이 실립니다.
    """
    structlog.contextvars.bind_contextvars(**fields)


@contextmanager
def scoped_log_context(**fields: LogScalar) -> Generator[None, None, None]:
    """블록 안에서만 유효한 로그 문맥을 만들고 빠져나갈 때 되돌립니다.

    전체를 지우지 않고 진입 시점의 값으로 복원하므로, 바깥 문맥(예: 상위
    ASGI 스코프)이 남아 있어도 그대로 보존됩니다.
    """
    tokens = structlog.contextvars.bind_contextvars(**fields)
    try:
        yield
    finally:
        structlog.contextvars.reset_contextvars(**tokens)


def log_event(
    logger: BoundLogger,
    level: int,
    event: str,
    *,
    error_code: str | None = None,
    diagnostic_message: str | None = None,
    state: str | None = None,
    exc_info: bool | BaseException = False,
    **fields: LogScalar,
) -> None:
    """정해진 운영 필드만 담아 구조화 로그 한 줄을 남깁니다.

    `diagnostic_message`에는 호출부가 미리 적어 둔 고정 문구만 넣습니다.
    예외 메시지나 외부 입력을 그대로 넘기면 안 됩니다.
    """
    payload: dict[str, Any] = {
        key: value for key, value in fields.items() if key not in _RESERVED_FIELDS
    }
    if error_code is not None:
        payload["error_code"] = error_code
    if diagnostic_message is not None:
        payload["diagnostic_message"] = diagnostic_message
    if state is not None:
        payload["state"] = state
    logger.log(level, event, exc_info=exc_info, **payload)


__all__ = [
    "SENSITIVE_DEPENDENCY_LOGGERS",
    "BoundLogger",
    "LogScalar",
    "bind_log_context",
    "configure_logging",
    "get_logger",
    "log_event",
    "scoped_log_context",
]
