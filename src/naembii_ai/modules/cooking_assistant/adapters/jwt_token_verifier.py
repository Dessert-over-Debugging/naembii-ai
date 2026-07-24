"""PyJWT를 사용해 Backend Access Token을 검증합니다."""

import asyncio
from typing import Protocol, TypeAlias, cast

import jwt
from jwt import PyJWK, PyJWKClient
from jwt.algorithms import AllowedPublicKeys

from naembii_ai.config import AuthSettings
from naembii_ai.modules.cooking_assistant.application.ports import (
    TokenVerificationError,
)
from naembii_ai.modules.cooking_assistant.domain.session_context import VerifiedPrincipal

VerificationKey: TypeAlias = AllowedPublicKeys | PyJWK | str | bytes

_INVALID_AUTHORIZATION_HEADER = "invalid authorization header"
_ACCESS_TOKEN_REJECTED = "access token rejected"


class SigningKeyResolver(Protocol):
    """JWT 헤더에 해당하는 검증 키를 찾는 동작을 분리합니다."""

    def resolve(self, token: str) -> VerificationKey:
        """원본 JWT에 지정된 서명 키를 반환합니다."""
        ...


class JwksSigningKeyResolver:
    """캐시된 JWKS에서 JWT 서명 키를 찾습니다."""

    def __init__(self, auth_settings: AuthSettings) -> None:
        self._client = PyJWKClient(
            str(auth_settings.jwks_url),
            cache_keys=True,
            timeout=auth_settings.jwks_fetch_timeout_seconds,
        )

    def resolve(self, token: str) -> PyJWK:
        """JWKS의 `kid`와 일치하는 공개 키를 반환합니다."""
        return self._client.get_signing_key_from_jwt(token)


class JwtAccessTokenVerifier:
    """설정된 인증 계약을 모두 통과한 사용자 주체만 반환합니다."""

    def __init__(
        self,
        auth_settings: AuthSettings,
        key_resolver: SigningKeyResolver,
    ) -> None:
        self._settings = auth_settings
        self._key_resolver = key_resolver

    async def verify(self, authorization_header: str) -> VerifiedPrincipal:
        """Bearer Token의 서명과 필수 claim을 검증합니다."""
        try:
            token = self._parse_authorization_header(authorization_header)
        except ValueError as error:
            raise TokenVerificationError(_INVALID_AUTHORIZATION_HEADER) from error

        try:
            claims = await asyncio.to_thread(self._resolve_and_decode, token)
            if claims.get(self._settings.token_type_claim) != self._settings.required_token_type:
                raise ValueError("unexpected token type")

            subject = claims.get("sub")
            if not isinstance(subject, str) or not subject:
                raise ValueError("invalid subject")
            return VerifiedPrincipal(user_id=subject)
        except Exception as error:
            raise TokenVerificationError(_ACCESS_TOKEN_REJECTED) from error

    @staticmethod
    def _parse_authorization_header(authorization_header: str) -> str:
        parts = authorization_header.split()
        if len(parts) != 2 or parts[0].casefold() != "bearer":
            raise ValueError("invalid bearer authorization")
        return parts[1]

    def _resolve_and_decode(self, token: str) -> dict[str, object]:
        verification_key = self._key_resolver.resolve(token)
        claims = jwt.decode(
            token,
            key=verification_key,
            algorithms=list(self._settings.algorithms),
            issuer=self._settings.issuer,
            audience=self._settings.audience,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
        return cast(dict[str, object], claims)


__all__ = [
    "JwksSigningKeyResolver",
    "JwtAccessTokenVerifier",
    "SigningKeyResolver",
]
