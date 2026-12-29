"""A stand-in identity provider: signed codes, PKCE and nonce, four synthetic users.

It never ships: the package is excluded from the wheel, and protected environments refuse
``MA_IDENTITY_BACKEND=stub``.

Implements: T-128, SC-36
"""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from itsdangerous import BadSignature, URLSafeSerializer

from merchandising_assistant.api.auth import challenge_of
from merchandising_assistant.domain.errors import SignInError
from merchandising_assistant.ports import Clock

ISSUER = "https://stub-idp.invalid"
CLIENT_ID = "merchandising-assistant"
USERS = {
    "merchandiser": "merchandiser",
    "merchandiser2": "merchandiser",
    "steward": "data_steward",
    "auditor": "auditor",
    "engineer": "data_engineer",
}


class StubIdentity:
    issuer = ISSUER
    client_id = CLIENT_ID

    def __init__(self, key: str, clock: Clock) -> None:
        self._codes = URLSafeSerializer(key, salt="stub-idp-code")
        self._clock = clock

    def authorization_url(self, state: str, nonce: str, challenge: str, redirect_uri: str) -> str:
        query = {"state": state, "nonce": nonce, "challenge": challenge, "redirect_uri": redirect_uri}
        return f"/stub-idp/authorize?{urlencode(query)}"

    def code_for(self, user: str, nonce: str, challenge: str, claims: Mapping[str, Any] | None = None) -> str:
        """``claims`` overrides the token's claims, so tests can make a wrong token."""
        now: datetime = self._clock.now()
        token = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": f"stub-{user}",
            "exp": int(now.timestamp()) + 300,
            "nonce": nonce,
            "groups": [USERS[user]],
            **(claims or {}),
        }
        return str(self._codes.dumps({"claims": token, "challenge": challenge}))

    def exchange(self, code: str, verifier: str, redirect_uri: str) -> Mapping[str, Any]:
        try:
            body = self._codes.loads(code)
        except BadSignature as exc:
            raise SignInError("wrong signature") from exc
        if not hmac.compare_digest(str(body["challenge"]), challenge_of(verifier)):
            raise SignInError("wrong code verifier")
        return dict(body["claims"])

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/stub-idp/authorize", include_in_schema=False)
        def authorize(request: Request) -> Response:
            query = dict(request.query_params)
            user = query.get("user")
            if user not in USERS:
                links = "".join(
                    f'<li><a href="/stub-idp/authorize?{urlencode({**query, "user": name})}">{name}</a></li>'.replace(
                        "&", "&amp;"
                    )
                    for name in USERS
                )
                page = (
                    '<!DOCTYPE html><html lang="en"><head><title>Stub sign-in</title></head>'
                    f"<body><main><h1>Stub sign-in</h1><ul>{links}</ul></main></body></html>"
                )
                return HTMLResponse(page)
            code = self.code_for(user, query.get("nonce", ""), query.get("challenge", ""))
            # Only this application's own callback: the stub is not an open redirect.
            return RedirectResponse(f"/auth/callback?{urlencode({'code': code, 'state': query.get('state', '')})}", 302)

        return router
