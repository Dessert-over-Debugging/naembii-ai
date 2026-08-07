"""테스트 전체가 공유하는 fixture를 정의합니다."""

import logging
from collections.abc import Iterator

import pytest
import structlog

from naembii_ai.core.logging import SENSITIVE_DEPENDENCY_LOGGERS

# configure_logging이 건드리는 프로세스 전역 로거입니다. 되돌리지 않으면
# 앞선 테스트가 남긴 핸들러가 뒤 테스트의 캡처 스트림을 가로챕니다.
_TOUCHED_LOGGER_NAMES = (
    *SENSITIVE_DEPENDENCY_LOGGERS,
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
)


@pytest.fixture
def isolated_logging() -> Iterator[None]:
    """로깅을 구성하는 테스트가 전역 상태를 남기지 않게 격리합니다."""
    root = logging.getLogger()
    saved_root_handlers = list(root.handlers)
    saved_root_level = root.level
    saved_structlog_config = structlog.get_config()
    saved_context = structlog.contextvars.get_contextvars()
    saved_loggers = {
        name: (
            logging.getLogger(name).level,
            logging.getLogger(name).propagate,
            list(logging.getLogger(name).handlers),
        )
        for name in _TOUCHED_LOGGER_NAMES
    }

    try:
        yield
    finally:
        root.handlers.clear()
        root.handlers.extend(saved_root_handlers)
        root.setLevel(saved_root_level)
        for name, (level, propagate, handlers) in saved_loggers.items():
            restored = logging.getLogger(name)
            restored.setLevel(level)
            restored.propagate = propagate
            restored.handlers.clear()
            restored.handlers.extend(handlers)
        structlog.configure(**saved_structlog_config)
        structlog.contextvars.clear_contextvars()
        if saved_context:
            structlog.contextvars.bind_contextvars(**saved_context)
