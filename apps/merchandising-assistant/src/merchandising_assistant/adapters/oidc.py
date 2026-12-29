"""A real OpenID Connect provider over httpx, with ID token verification by PyJWT.

``JwksTokenVerifier`` checks the signature against the provider's published keys with a fixed
algorithm allow-list, and the issuer, audience and expiry. The nonce must be present here and is
compared with the value of this sign-in in ``api/auth.py``, where the login state is.

Implements: T-128, SC-01, SC-02, FR-ASK-04
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from merchandising_assistant.domain.errors import IdentityProviderError, SignInError
from merchandising_assistant.ports import TokenVerifier

# Public-key signatures only: "none" and the HMAC family are never accepted.
ALGORITHMS = ("RS256", "PS256", "ES256")
CLOCK_SKEW_SECONDS = 30
JWKS_MAX_AGE_SECONDS = 3600  # a key the provider withdrew stops being trusted within this time
JWKS_MIN_REFRESH_SECONDS = 60  # limits the refetches that tokens with unknown key IDs can cause
_REQUIRED_CLAIMS = ["iss", "sub", "aud", "exp", "iat", "nonce"]
_ENDPOINTS = ("authorization_endpoint", "token_endpoint", "jwks_uri")


@dataclass(frozen=True)
class _KeySet:
    uri: str
    fetched_at: float
    keys: Mapping[str, jwt.PyJWK]


class JwksTokenVerifier:
    def __init__(
        self, issuer: str, client_id: str, http: httpx.Client, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        self._issuer, self._client_id = issuer, client_id
        self._http, self._monotonic = http, monotonic
        self._cache: _KeySet | None = None

    def verify(self, id_token: str, jwks_uri: str) -> Mapping[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)  # only to choose the key
        except jwt.PyJWTError as exc:
            raise SignInError("the ID token is not readable") from exc
        if header.get("alg") not in ALGORITHMS:
            raise SignInError("the ID token algorithm is not allowed")
        kid = header.get("kid")
        if not kid:
            raise SignInError("the ID token names no key")
        key = self._key(str(kid), jwks_uri)
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key,
                algorithms=list(ALGORITHMS),
                issuer=self._issuer,
                audience=self._client_id,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": _REQUIRED_CLAIMS, "enforce_minimum_key_length": True},
            )
        except jwt.PyJWTError as exc:
            raise SignInError("the ID token was not accepted") from exc
        return claims

    def _key(self, kid: str, jwks_uri: str) -> jwt.PyJWK:
        cache, now = self._cache, self._monotonic()
        stale = cache is None or cache.uri != jwks_uri or now - cache.fetched_at >= JWKS_MAX_AGE_SECONDS
        # A key ID not seen before usually means the provider rotated its keys.
        if cache is None or stale or (kid not in cache.keys and now - cache.fetched_at >= JWKS_MIN_REFRESH_SECONDS):
            cache = self._cache = self._fetch(jwks_uri, now)
        key = cache.keys.get(kid)
        if key is None:
            raise SignInError("the ID token is signed with an unknown key")
        return key

    def _fetch(self, jwks_uri: str, now: float) -> _KeySet:
        try:
            response = self._http.get(jwks_uri)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("not a key set")
            found = jwt.PyJWKSet.from_dict(body)
        except (httpx.HTTPError, ValueError, jwt.PyJWTError) as exc:
            raise IdentityProviderError("the identity provider's keys are unavailable") from exc
        keys = {
            key.key_id: key
            for key in found.keys
            if isinstance(key.key_id, str) and key.key_type in ("RSA", "EC") and key.public_key_use in (None, "sig")
        }
        return _KeySet(jwks_uri, now, keys)


class OidcProvider:
    def __init__(
        self, issuer: str, client_id: str, client_secret: str, http: httpx.Client, verify: TokenVerifier
    ) -> None:
        self.issuer, self.client_id = issuer, client_id
        self._secret, self._http, self._verify = client_secret, http, verify
        self._metadata: dict[str, Any] | None = None

    def _discover(self) -> dict[str, Any]:
        if self._metadata is None:
            try:
                response = self._http.get(f"{self.issuer.rstrip('/')}/.well-known/openid-configuration")
                response.raise_for_status()
                found = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise IdentityProviderError("the identity provider is unreachable") from exc
            if not isinstance(found, dict) or found.get("issuer") != self.issuer:
                raise IdentityProviderError("the discovery document names another issuer")
            # The client secret, the code and the keys never travel in clear text for an https issuer.
            scheme = "https://" if self.issuer.startswith("https://") else "http"
            if not all(str(found.get(name, "")).startswith(scheme) for name in _ENDPOINTS):
                raise IdentityProviderError("the discovery document has a missing or insecure endpoint")
            self._metadata = found
        return self._metadata

    def authorization_url(self, state: str, nonce: str, challenge: str, redirect_uri: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": "openid",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self._discover()['authorization_endpoint']}?{query}"

    def exchange(self, code: str, verifier: str, redirect_uri: str) -> Mapping[str, Any]:
        metadata = self._discover()
        try:
            response = self._http.post(
                metadata["token_endpoint"],
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                },
                auth=(self.client_id, self._secret),
            )
        except httpx.HTTPError as exc:
            raise IdentityProviderError("the identity provider is unreachable") from exc
        if 400 <= response.status_code < 500:
            raise SignInError("the code was refused")
        if response.status_code != 200:
            raise IdentityProviderError("the identity provider failed")
        try:
            body = response.json()
        except ValueError as exc:
            raise IdentityProviderError("the identity provider failed") from exc
        token = body.get("id_token") if isinstance(body, dict) else None
        if not isinstance(token, str):
            raise SignInError("no ID token")
        return self._verify.verify(token, str(metadata["jwks_uri"]))
