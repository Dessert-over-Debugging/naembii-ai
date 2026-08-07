"""JWT Access Token 검증 어댑터의 인증 경계를 확인합니다.

토큰 모양은 Backend 계약을 따릅니다: HS256 공유 비밀 서명,
claim은 sub(사용자 UUID)·role·iat·exp이며 iss·aud·token_type은 없습니다.
"""

import time
from datetime import UTC, datetime

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key

from naembii_ai.config import AuthSettings
from naembii_ai.modules.cooking_assistant.adapters.jwt_token_verifier import (
    JwtAccessTokenVerifier,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    TokenVerificationError,
)
from naembii_ai.modules.cooking_assistant.domain.session_context import VerifiedPrincipal

# Backend와 공유하는 사용자용 서명 비밀을 대신하는 테스트 값입니다.
# 32바이트 미만이면 PyJWT가 RFC 7518 권고 위반 경고를 내므로 그 이상으로 둡니다.
USER_JWT_SECRET = "test-user-jwt-secret-0123456789abcdef"
# Backend가 관리자 토큰에만 쓰는 별도 키를 대신하는 테스트 값입니다.
ADMIN_JWT_SECRET = "test-admin-jwt-secret-0123456789abcdef"
SUBJECT = "3f2c8a54-9d1e-4c6b-8a52-7b1f9e2d4c60"
ISSUED_AT = datetime(2026, 1, 1, tzinfo=UTC)
VALID_EXPIRATION = datetime(2100, 1, 1, tzinfo=UTC)
EXPIRED_AT = datetime(2000, 1, 1, tzinfo=UTC)


def create_verifier() -> JwtAccessTokenVerifier:
    """운영 인증 계약과 같은 설정으로 검증기를 만듭니다."""
    return JwtAccessTokenVerifier(AuthSettings(jwt_secret=USER_JWT_SECRET))


def create_claims() -> dict[str, object]:
    """Backend가 발급하는 access token과 같은 claim 집합을 만듭니다."""
    return {
        "sub": SUBJECT,
        "role": "MEMBER",
        "iat": ISSUED_AT,
        "exp": VALID_EXPIRATION,
    }


def encode_hs256_token(
    claims: dict[str, object],
    secret: str = USER_JWT_SECRET,
) -> str:
    """Backend와 같은 방식(HS256, kid 없음)으로 토큰을 만듭니다.

    PyJWT encode는 claim 형식을 검사하지 않으므로(문자열 아닌 sub, 숫자 아닌
    iat도 그대로 실림) 오형식 토큰도 이 헬퍼로 만듭니다.
    """
    return jwt.encode(claims, secret, algorithm="HS256")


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


async def test_valid_member_token_returns_verified_principal() -> None:
    token = encode_hs256_token(create_claims())

    principal = await create_verifier().verify(f"Bearer {token}")

    assert principal == VerifiedPrincipal(user_id=SUBJECT)


async def test_valid_guest_token_is_accepted() -> None:
    claims = create_claims()
    claims["role"] = "GUEST"
    token = encode_hs256_token(claims)

    principal = await create_verifier().verify(f"Bearer {token}")

    assert principal.user_id == SUBJECT


async def test_expired_token_is_rejected() -> None:
    claims = create_claims()
    claims["exp"] = EXPIRED_AT
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_token_signed_with_different_secret_is_rejected() -> None:
    token = encode_hs256_token(create_claims(), secret="other-user-jwt-secret-0123456789abcdef")

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_admin_role_signed_with_user_secret_is_rejected() -> None:
    # Backend도 사용자 키로 서명된 ADMIN role을 거부합니다. 서명이 유효해도
    # role만으로 관리자 권한이 생기면 안 됩니다.
    claims = create_claims()
    claims["role"] = "ADMIN"
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_admin_token_signed_with_admin_secret_is_rejected() -> None:
    # 이 서비스는 관리자용 키를 아예 받지 않으므로 서명 단계에서 거부됩니다.
    claims = create_claims()
    claims["role"] = "ADMIN"
    token = encode_hs256_token(claims, secret=ADMIN_JWT_SECRET)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_unknown_role_is_rejected() -> None:
    claims = create_claims()
    claims["role"] = "SUPERUSER"
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_non_string_role_is_rejected() -> None:
    claims = create_claims()
    claims["role"] = 1
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_rs256_signed_token_is_rejected() -> None:
    # 허용 알고리즘이 HS256 하나뿐이므로 다른 알고리즘은 서명 검증 전에
    # 거부되어야 합니다(알고리즘 혼동 방지).
    private_key = generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(create_claims(), private_key, algorithm="RS256")

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_unsigned_none_algorithm_token_is_rejected() -> None:
    token = jwt.encode(create_claims(), key=None, algorithm="none")

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


@pytest.mark.parametrize("missing_claim", ["sub", "role", "iat", "exp"])
async def test_token_without_required_claim_is_rejected(missing_claim: str) -> None:
    claims = create_claims()
    del claims[missing_claim]
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_non_uuid_subject_is_rejected() -> None:
    claims = create_claims()
    claims["sub"] = "not-a-uuid"
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_non_string_subject_is_rejected() -> None:
    claims = create_claims()
    claims["sub"] = 123
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_malformed_issued_at_is_rejected() -> None:
    claims = create_claims()
    claims["iat"] = "not-a-number"
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_extra_claims_outside_backend_contract_are_ignored() -> None:
    # Backend가 계약에 없는 claim을 추가로 실어도(특히 aud는 PyJWT 기본
    # 동작이 거부라 함정) 기존 토큰 검증이 통째로 죽으면 안 됩니다.
    claims = create_claims()
    claims["iss"] = "https://backend.example.test"
    claims["aud"] = "some-service"
    claims["token_type"] = "access"
    token = encode_hs256_token(claims)

    principal = await create_verifier().verify(f"Bearer {token}")

    assert principal.user_id == SUBJECT


async def test_issued_at_within_clock_skew_leeway_is_accepted() -> None:
    # 발급 서버 시계가 조금 앞서도 신선한 토큰이 거부되면 안 됩니다.
    claims = create_claims()
    claims["iat"] = int(time.time()) + 10
    token = encode_hs256_token(claims)

    principal = await create_verifier().verify(f"Bearer {token}")

    assert principal.user_id == SUBJECT


async def test_issued_at_beyond_clock_skew_leeway_is_rejected() -> None:
    claims = create_claims()
    claims["iat"] = int(time.time()) + 300
    token = encode_hs256_token(claims)

    await assert_rejected_without_token_leak(create_verifier(), f"Bearer {token}", token)


async def test_authorization_header_without_bearer_scheme_is_rejected() -> None:
    token = encode_hs256_token(create_claims())

    await assert_rejected_without_token_leak(create_verifier(), token, token)


async def test_authorization_header_with_empty_token_is_rejected() -> None:
    authorization_header = "Bearer "

    await assert_rejected_without_token_leak(
        create_verifier(),
        authorization_header,
        authorization_header,
    )


async def test_lowercase_bearer_scheme_is_accepted() -> None:
    token = encode_hs256_token(create_claims())

    principal = await create_verifier().verify(f"bearer {token}")

    assert principal.user_id == SUBJECT


async def test_authorization_header_with_multiple_tokens_is_rejected() -> None:
    token = encode_hs256_token(create_claims())

    await assert_rejected_without_token_leak(
        create_verifier(),
        f"Bearer {token} extra-token",
        token,
    )
