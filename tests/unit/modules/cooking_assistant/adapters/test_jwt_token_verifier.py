"""JWT Access Token 검증 어댑터의 인증 경계를 확인합니다."""

import base64
import hashlib
import hmac
import json
import threading
from datetime import UTC, datetime

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import (
    RSAPrivateKey,
    RSAPublicKey,
    generate_private_key,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jwt import PyJWK

from naembii_ai.config import AuthSettings
from naembii_ai.modules.cooking_assistant.adapters.jwt_token_verifier import (
    JwtAccessTokenVerifier,
    VerificationKey,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    TokenVerificationError,
)
from naembii_ai.modules.cooking_assistant.domain.session_context import VerifiedPrincipal

ISSUER = "https://auth.example.test"
AUDIENCE = "naembii-ai"
SUBJECT = "test-subject"
VALID_EXPIRATION = datetime(2100, 1, 1, tzinfo=UTC)
EXPIRED_AT = datetime(2000, 1, 1, tzinfo=UTC)


class StubSigningKeyResolver:
    """테스트가 지정한 공개 키만 반환합니다."""

    def __init__(self, verification_key: VerificationKey) -> None:
        self._verification_key = verification_key

    def resolve(self, token: str) -> VerificationKey:
        del token
        return self._verification_key


class FailingSigningKeyResolver:
    """키 조회 실패를 재현합니다."""

    def resolve(self, token: str) -> PyJWK:
        del token
        raise LookupError("signing key unavailable")


class ThreadRecordingSigningKeyResolver(StubSigningKeyResolver):
    """키 조회가 실행된 스레드를 기록합니다."""

    def __init__(self, verification_key: VerificationKey) -> None:
        super().__init__(verification_key)
        self.thread_id: int | None = None

    def resolve(self, token: str) -> VerificationKey:
        self.thread_id = threading.get_ident()
        return super().resolve(token)


@pytest.fixture
def rsa_key_pair() -> tuple[RSAPrivateKey, RSAPublicKey]:
    private_key = generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


def create_auth_settings() -> AuthSettings:
    """운영 인증 계약과 같은 테스트 설정을 만듭니다."""
    return AuthSettings(
        issuer=ISSUER,
        audience=AUDIENCE,
        jwks_url="https://auth.example.test/.well-known/jwks.json",
    )


def create_claims() -> dict[str, object]:
    """유효한 토큰에 필요한 최소 claim을 만듭니다."""
    return {
        "exp": VALID_EXPIRATION,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": SUBJECT,
        "token_type": "access",
    }


def encode_rs256_token(
    private_key: RSAPrivateKey,
    claims: dict[str, object],
) -> str:
    """고정된 테스트 키 식별자로 RS256 토큰을 만듭니다."""
    return jwt.encode(
        claims,
        private_key,
        algorithm="RS256",
        headers={"kid": "test-key"},
    )


def encode_hs256_token_with_public_key_pem(
    public_key: RSAPublicKey,
    claims: dict[str, object],
) -> str:
    """공개 키를 HMAC 비밀값으로 오용한 혼동 공격 토큰을 만듭니다."""
    public_key_pem = public_key.public_bytes(
        encoding=Encoding.PEM,
        format=PublicFormat.SubjectPublicKeyInfo,
    )
    header = {"alg": "HS256", "kid": "test-key", "typ": "JWT"}
    encoded_header = _base64url_encode(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode()
    )
    encoded_claims = _base64url_encode(
        json.dumps(
            claims,
            default=_encode_datetime,
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
    )
    signing_input = b".".join((encoded_header, encoded_claims))
    signature = hmac.new(public_key_pem, signing_input, hashlib.sha256).digest()
    return b".".join((encoded_header, encoded_claims, _base64url_encode(signature))).decode()


def _encode_datetime(value: object) -> int:
    if isinstance(value, datetime):
        return int(value.timestamp())
    raise TypeError("unsupported claim value")


def _base64url_encode(value: bytes) -> bytes:
    return base64.urlsafe_b64encode(value).rstrip(b"=")


def create_verifier(verification_key: VerificationKey) -> JwtAccessTokenVerifier:
    """지정한 키만 신뢰하는 검증기를 만듭니다."""
    return JwtAccessTokenVerifier(
        create_auth_settings(),
        StubSigningKeyResolver(verification_key),
    )


async def assert_rejected_without_token_leak(
    verifier: JwtAccessTokenVerifier,
    authorization_header: str,
    protected_value: str,
) -> None:
    """거부 오류가 보호할 입력을 노출하지 않는지 확인합니다."""
    with pytest.raises(TokenVerificationError) as caught:
        await verifier.verify(authorization_header)

    if protected_value in str(caught.value):
        pytest.fail("인증 오류 메시지에 보호할 입력이 포함되었습니다.")


async def test_valid_token_returns_verified_principal(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    token = encode_rs256_token(private_key, create_claims())
    verifier = create_verifier(public_key)

    principal = await verifier.verify(f"Bearer {token}")

    assert principal == VerifiedPrincipal(user_id=SUBJECT)


async def test_token_signed_by_different_key_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    _, trusted_public_key = rsa_key_pair
    untrusted_private_key = generate_private_key(public_exponent=65537, key_size=2048)
    token = encode_rs256_token(untrusted_private_key, create_claims())

    await assert_rejected_without_token_leak(
        create_verifier(trusted_public_key),
        f"Bearer {token}",
        token,
    )


async def test_expired_token_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    claims = create_claims()
    claims["exp"] = EXPIRED_AT
    token = encode_rs256_token(private_key, claims)

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        f"Bearer {token}",
        token,
    )


async def test_token_with_wrong_issuer_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    claims = create_claims()
    claims["iss"] = "https://different-issuer.example.test"
    token = encode_rs256_token(private_key, claims)

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        f"Bearer {token}",
        token,
    )


async def test_token_with_wrong_audience_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    claims = create_claims()
    claims["aud"] = "different-audience"
    token = encode_rs256_token(private_key, claims)

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        f"Bearer {token}",
        token,
    )


async def test_hs256_public_key_confusion_token_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    _, public_key = rsa_key_pair
    token = encode_hs256_token_with_public_key_pem(public_key, create_claims())

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        f"Bearer {token}",
        token,
    )


async def test_token_without_subject_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    claims = create_claims()
    del claims["sub"]
    token = encode_rs256_token(private_key, claims)

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        f"Bearer {token}",
        token,
    )


async def test_refresh_token_type_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    claims = create_claims()
    claims["token_type"] = "refresh"
    token = encode_rs256_token(private_key, claims)

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        f"Bearer {token}",
        token,
    )


async def test_authorization_header_without_bearer_scheme_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    token = encode_rs256_token(private_key, create_claims())

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        token,
        token,
    )


async def test_authorization_header_with_empty_token_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    _, public_key = rsa_key_pair
    authorization_header = "Bearer "

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        authorization_header,
        authorization_header,
    )


async def test_lowercase_bearer_scheme_is_accepted(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    token = encode_rs256_token(private_key, create_claims())

    principal = await create_verifier(public_key).verify(f"bearer {token}")

    assert principal.user_id == SUBJECT


async def test_authorization_header_with_multiple_tokens_is_rejected(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    token = encode_rs256_token(private_key, create_claims())

    await assert_rejected_without_token_leak(
        create_verifier(public_key),
        f"Bearer {token} extra-token",
        token,
    )


async def test_signing_key_resolution_failure_is_rejected_without_token_leak(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, _ = rsa_key_pair
    token = encode_rs256_token(private_key, create_claims())
    verifier = JwtAccessTokenVerifier(
        create_auth_settings(),
        FailingSigningKeyResolver(),
    )

    await assert_rejected_without_token_leak(
        verifier,
        f"Bearer {token}",
        token,
    )


async def test_key_resolution_runs_outside_event_loop_thread(
    rsa_key_pair: tuple[RSAPrivateKey, RSAPublicKey],
) -> None:
    private_key, public_key = rsa_key_pair
    token = encode_rs256_token(private_key, create_claims())
    resolver = ThreadRecordingSigningKeyResolver(public_key)
    verifier = JwtAccessTokenVerifier(create_auth_settings(), resolver)
    event_loop_thread_id = threading.get_ident()

    await verifier.verify(f"Bearer {token}")

    assert resolver.thread_id != event_loop_thread_id
