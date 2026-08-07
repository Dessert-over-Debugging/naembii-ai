"""PyJWT를 사용해 Backend Access Token을 검증합니다."""

from typing import cast
from uuid import UUID

import jwt

from naembii_ai.config import AuthSettings
from naembii_ai.modules.cooking_assistant.application.ports import (
    TokenVerificationError,
)
from naembii_ai.modules.cooking_assistant.domain.session_context import VerifiedPrincipal

_INVALID_AUTHORIZATION_HEADER = "invalid authorization header"
_ACCESS_TOKEN_REJECTED = "access token rejected"

# Backend 인증 계약이 HS256 하나로 고정되어 있어 설정이 아니라 코드 불변식입니다.
# 다른 알고리즘 도입은 Backend 계약 개정과 함께 코드 변경으로 다룹니다.
_ALLOWED_ALGORITHMS = ("HS256",)
# Backend가 사용자용 JWT_SECRET으로 서명하는 role만 받습니다. ADMIN은 별도
# 키(ADMIN_SECRET)를 쓰는 관리자 토큰이므로 서명이 통과해도 거부합니다.
# NOTE: admin은 요리비서를 사용할 필요가 없음
_ALLOWED_ROLES = frozenset({"GUEST", "MEMBER"})
# 현행 Backend access token이 항상 담는 필수 claim입니다
# (iss·aud·token_type은 없습니다). 필수 claim 변경은 Backend 계약과 함께 진행합니다.
_REQUIRED_CLAIMS = ("exp", "sub", "iat", "role")


class JwtAccessTokenVerifier:
    """설정된 인증 계약을 모두 통과한 사용자 주체만 반환합니다."""

    def __init__(self, auth_settings: AuthSettings) -> None:
        self._settings = auth_settings

    async def verify(self, authorization_header: str) -> VerifiedPrincipal:
        """Bearer Token의 서명과 필수 claim을 검증합니다."""
        try:
            token = self._parse_authorization_header(authorization_header)
        except ValueError as error:
            raise TokenVerificationError(_INVALID_AUTHORIZATION_HEADER) from error

        try:
            # HS256 검증은 네트워크 없이 끝나는 HMAC 연산이라 이벤트 루프를
            # 막지 않습니다(과거 JWKS 조회처럼 스레드로 옮길 필요가 없습니다).
            claims = self._decode(token)
            subject = claims.get("sub")
            if not isinstance(subject, str):
                raise ValueError("invalid subject")
            # Backend는 사용자 UUID를 sub로 발급하므로 형식이 다르면 거부합니다.
            UUID(subject)

            role = claims.get("role")
            if not isinstance(role, str) or role not in _ALLOWED_ROLES:
                raise ValueError("role is not allowed")

            return VerifiedPrincipal(user_id=subject)
        except Exception as error:
            raise TokenVerificationError(_ACCESS_TOKEN_REJECTED) from error

    @staticmethod
    def _parse_authorization_header(authorization_header: str) -> str:
        parts = authorization_header.split()
        if len(parts) != 2 or parts[0].casefold() != "bearer":
            raise ValueError("invalid bearer authorization")
        return parts[1]

    def _decode(self, token: str) -> dict[str, object]:
        claims = jwt.decode(
            token,
            key=self._settings.jwt_secret.get_secret_value(),
            algorithms=list(_ALLOWED_ALGORITHMS),
            # Backend가 계약에 없는 claim(aud 등)을 추가로 실어도 검증이
            # 통째로 죽지 않게 무시합니다. audience 개념 도입은 이 서비스
            # 갱신을 포함한 계약 개정으로만 다룹니다.
            options={"require": list(_REQUIRED_CLAIMS), "verify_aud": False},
            # 발급 서버와의 시계 차이만큼 exp·iat 판정을 완화합니다.
            leeway=self._settings.clock_skew_leeway_seconds,
        )
        return cast(dict[str, object], claims)


__all__ = [
    "JwtAccessTokenVerifier",
]
