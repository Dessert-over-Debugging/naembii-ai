"""추적 클라이언트가 서비스를 막지 않고 식별자를 가명으로 바꾸는지 확인합니다."""

import re

import pytest
from pydantic import SecretStr

from naembii_ai.config import AppEnvironment, LangfuseSettings
from naembii_ai.core.langfuse import LangfuseTelemetry, pseudonymize

PRODUCT_SESSION_ID = "9f1d0f38-2c7f-4a1a-9a01-6a0f4a5b7c21"
KEY = b"pseudonym-key-for-tests"


def test_disabled_settings_need_no_credentials() -> None:
    """추적을 쓰지 않는 배포는 자격증명 없이 기동해야 합니다."""
    settings = LangfuseSettings()

    assert settings.enabled is False
    assert LangfuseTelemetry.create(settings, environment=AppEnvironment.TEST) is None


def test_enabled_settings_require_every_value_without_a_universal_default() -> None:
    """켜 두고 값을 빠뜨린 배포는 기동에서 막아야 합니다."""
    with pytest.raises(ValueError) as failure:
        LangfuseSettings(enabled=True, public_key="pk")

    message = str(failure.value)
    for required in (
        "secret_key",
        "base_url",
        "session_pseudonym_key",
        "transcript_export_enabled",
    ):
        assert required in message


def test_empty_secrets_are_rejected_like_missing_ones() -> None:
    """빈 문자열도 값이라 "빠졌는지"만 보면 통과합니다.

    빈 자격증명으로 뜨면 잘못된 설정이 장애가 아니라 조용한 오작동이 됩니다.
    """
    with pytest.raises(ValueError):
        LangfuseSettings(
            enabled=True,
            public_key="pk",
            secret_key=SecretStr(""),
            base_url="https://example.invalid",
            transcript_export_enabled=True,
            session_pseudonym_key=SecretStr("k" * 32),
        )


def test_a_short_pseudonym_key_is_rejected() -> None:
    """빈 키로도 HMAC은 그럴듯한 값을 뱉습니다.

    되돌리기 어렵다는 전제가 깨진 줄 모른 채 원본 식별자가 국외로 나가므로,
    적어도 실수로 비워 둔 값은 기동에서 걸러야 합니다. 이 하한이 전수 대입을
    막아 주지는 않습니다(T-027).
    """
    with pytest.raises(ValueError):
        LangfuseSettings(
            enabled=True,
            public_key="pk",
            secret_key=SecretStr("sk"),
            base_url="https://example.invalid",
            transcript_export_enabled=True,
            session_pseudonym_key=SecretStr("1234"),
        )


def test_enabled_settings_reject_a_sample_rate_of_zero() -> None:
    """0은 SDK가 조용히 1.0으로 되돌리므로 받지 않아야 합니다."""
    with pytest.raises(ValueError):
        LangfuseSettings(sample_rate=0.0)


def test_pseudonym_is_stable_for_the_same_session() -> None:
    """재접속해도 같은 요리 세션은 같은 값으로 묶여야 합니다."""
    first = pseudonymize(PRODUCT_SESSION_ID, key=KEY, environment=AppEnvironment.PRODUCTION)
    second = pseudonymize(PRODUCT_SESSION_ID, key=KEY, environment=AppEnvironment.PRODUCTION)

    assert first == second


def test_pseudonym_hides_the_original_identifier() -> None:
    """원본 식별자가 값에 그대로 남으면 안 됩니다."""
    pseudonym = pseudonymize(PRODUCT_SESSION_ID, key=KEY, environment=AppEnvironment.PRODUCTION)

    assert PRODUCT_SESSION_ID not in pseudonym
    # 접두어 없이 base64url 24자입니다(144비트). 길이를 정확히 고정해,
    # 표식을 다시 붙이거나 길이를 줄이면 이 테스트가 깨지게 합니다.
    assert len(pseudonym) == 24
    assert re.fullmatch(r"[A-Za-z0-9_-]{24}", pseudonym)


def test_pseudonym_differs_across_environments_and_keys() -> None:
    """환경이나 키가 다르면 같은 세션도 서로 이어지지 않아야 합니다."""
    production = pseudonymize(PRODUCT_SESSION_ID, key=KEY, environment=AppEnvironment.PRODUCTION)
    staging = pseudonymize(PRODUCT_SESSION_ID, key=KEY, environment=AppEnvironment.STAGING)
    rotated = pseudonymize(
        PRODUCT_SESSION_ID, key=b"other-key", environment=AppEnvironment.PRODUCTION
    )

    assert production != staging
    assert production != rotated
