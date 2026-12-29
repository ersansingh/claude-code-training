"""OIDC authorisation code flow with PKCE, server-side sessions and CSRF tokens.

The identity adapter verifies the token signature; issuer, audience, expiry and nonce are
checked here for every provider. Only hashes of session IDs and login states are stored.

Implements: T-128, SC-01, SC-02, FR-PRIV-02
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from itsdangerous import BadSignature, Signer

from merchandising_assistant.api.services import WebServices
from merchandising_assistant.domain.errors import AccessError, CsrfError, SignInError
from merchandising_assistant.domain.records import LoginState, Session

SESSION_COOKIE = "__Host-ma_session"
LOGIN_COOKIE = "__Host-ma_login"
ROLES = ("merchandiser", "data_steward", "auditor", "data_engineer")
HOME = {"merchandiser": "/", "data_steward": "/review", "auditor": "/audit", "data_engineer": "/operations"}
IDLE = timedelta(minutes=30)
ABSOLUTE = timedelta(hours=8)
LOGIN_TTL = timedelta(minutes=10)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def challenge_of(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")


def check_claims(claims: Mapping[str, Any], issuer: str, client_id: str, nonce: str, now: float) -> str:
    """The subject of a verified ID token, or SignInError."""
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    expiry = claims.get("exp")
    if claims.get("iss") != issuer:
        raise SignInError("wrong issuer")
    if client_id not in audiences or (len(audiences) > 1 and claims.get("azp") != client_id):
        raise SignInError("wrong audience")
    if not isinstance(expiry, int | float) or expiry <= now:
        raise SignInError("the token has expired")
    if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
        raise SignInError("wrong nonce")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise SignInError("no subject")
    return subject


class Sessions:
    def __init__(self, services: WebServices) -> None:
        self._s = services
        # itsdangerous signs with the last key and accepts any, so the first one is current.
        self._signer = Signer(list(reversed(services.session_keys)), digest_method=hashlib.sha256)

    def sign(self, value: str) -> str:
        return self._signer.sign(value).decode()

    def unsign(self, value: str | None) -> str | None:
        if not value:
            return None
        try:
            return self._signer.unsign(value).decode()
        except (BadSignature, UnicodeDecodeError):
            return None

    def start_login(self, redirect_uri: str) -> tuple[str, str]:
        """The identity provider URL and the signed cookie that binds this browser to it."""
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        url = self._s.identity.authorization_url(state, nonce, challenge_of(verifier), redirect_uri)
        self._s.store.create_login(LoginState(digest(state), nonce, verifier, self._s.clock.now()))
        return url, self.sign(state)

    def complete_login(self, code: str, state: str, cookie: str | None, redirect_uri: str) -> tuple[str, Session]:
        """The new session cookie value and the session."""
        bound = self.unsign(cookie)
        if bound is None or not hmac.compare_digest(bound.encode(), state.encode()):
            raise SignInError("the sign-in does not belong to this browser")
        login = self._s.store.take_login(digest(state))
        now = self._s.clock.now()
        if login is None or now - login.created_at > LOGIN_TTL:
            raise SignInError("the sign-in expired or was already used")
        claims = self._s.identity.exchange(code, login.verifier, redirect_uri)
        subject = check_claims(
            claims, self._s.identity.issuer, self._s.identity.client_id, login.nonce, now.timestamp()
        )
        claimed = claims.get("groups")
        groups = claimed if isinstance(claimed, list) else []  # a string would match by substring
        roles = tuple(r for r in ROLES if self._s.role_groups.get(r) in groups)
        if not roles:
            raise AccessError("no role is assigned to this user")
        # A fresh ID on every sign-in, so a planted cookie gives nothing.
        session_id = secrets.token_urlsafe(32)
        session = Session(digest(session_id), subject, roles, secrets.token_urlsafe(32), now, now)
        self._s.store.create_session(session)
        return self.sign(session_id), session

    def current(self, cookie: str | None) -> Session | None:
        session_id = self.unsign(cookie)
        if session_id is None:
            return None
        session = self._s.store.session(digest(session_id))
        if session is None:
            return None
        now = self._s.clock.now()
        if now - session.last_seen > IDLE or now - session.created_at > ABSOLUTE:
            self._s.store.delete_session(session.session_hash)
            return None
        self._s.store.touch_session(session.session_hash, now)
        return session

    def end(self, session: Session) -> None:
        self._s.store.delete_session(session.session_hash)

    @staticmethod
    def check_csrf(session: Session, header: str | None) -> None:
        if not header or not hmac.compare_digest(header.encode(), session.csrf_token.encode()):
            raise CsrfError("the CSRF token is missing or wrong")
