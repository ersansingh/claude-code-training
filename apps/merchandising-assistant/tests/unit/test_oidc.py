"""ID token verification against a provider's published keys, offline with keys made in the test.

Implements: T-128, SC-01
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

from merchandising_assistant import wiring
from merchandising_assistant.adapters.oidc import JwksTokenVerifier, OidcProvider
from merchandising_assistant.api.app import create_app
from merchandising_assistant.config import load_settings
from merchandising_assistant.domain.errors import ConfigError, IdentityProviderError, SignInError

ISSUER, CLIENT, JWKS = "https://idp.example", "merchandising-assistant", "https://idp.example/jwks"
SECRET = "unit-test-client-secret"  # pragma: allowlist secret
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())


def _jwk(key, kid, alg="RS256", **extra):
    algorithm = jwt.get_algorithm_by_name(alg)
    return {**json.loads(algorithm.to_jwk(key.public_key())), "kid": kid, "alg": alg, "use": "sig", **extra}


def _claims(**changes):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": CLIENT, "sub": "user-1", "nonce": "n-1", "iat": now, "exp": now + 300}
    claims.update(changes)
    return {name: value for name, value in claims.items() if value is not None}


def _token(claims=None, key=RSA_KEY, alg="RS256", kid="k1"):
    headers = {"kid": kid} if kid else {}
    return jwt.encode(claims or _claims(), key, algorithm=alg, headers=headers)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Provider:
    """A fake identity provider behind httpx.MockTransport."""

    def __init__(self, *keys):
        self.keys = list(keys) or [_jwk(RSA_KEY, "k1")]
        self.fetches, self.status, self.body, self.now = 0, 200, None, 0.0
        self.token, self.metadata = "", {}
        self.http = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        path = request.url.path
        if path.endswith("openid-configuration"):
            found = {
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "jwks_uri": JWKS,
            }
            return httpx.Response(200, json={**found, **self.metadata})
        if path == "/token":
            if isinstance(self.token, bytes):
                return httpx.Response(200, content=self.token)
            return httpx.Response(200, json={"id_token": self.token})
        self.fetches += 1
        if self.body is not None:
            return httpx.Response(self.status, content=self.body)
        return httpx.Response(self.status, json={"keys": self.keys})

    def verifier(self):
        return JwksTokenVerifier(ISSUER, CLIENT, self.http, lambda: self.now)


@pytest.mark.covers("T-128", "SC-01")
def test_a_correctly_signed_token_is_accepted_and_keys_are_cached():
    provider = Provider(_jwk(RSA_KEY, "k1"), _jwk(EC_KEY, "e1", "ES256"), _jwk(OTHER_KEY, "p1", "PS256"))
    verifier = provider.verifier()
    assert verifier.verify(_token(), JWKS)["sub"] == "user-1"
    assert verifier.verify(_token(key=EC_KEY, alg="ES256", kid="e1"), JWKS)["nonce"] == "n-1"
    assert verifier.verify(_token(key=OTHER_KEY, alg="PS256", kid="p1"), JWKS)["aud"] == CLIENT
    assert provider.fetches == 1


@pytest.mark.covers("T-128", "SC-01")
@pytest.mark.parametrize(
    "token",
    [
        pytest.param(_token(key=OTHER_KEY), id="wrong key"),
        pytest.param(_token(_claims(iss="https://other.example")), id="wrong issuer"),
        pytest.param(_token(_claims(aud="another-client")), id="wrong audience"),
        pytest.param(_token(_claims(exp=int(time.time()) - 120)), id="expired"),
        pytest.param(_token(_claims(iat=int(time.time()) + 600)), id="issued in the future"),
        pytest.param(_token(_claims(exp=None)), id="no expiry"),
        pytest.param(_token(_claims(nonce=None)), id="no nonce"),
        pytest.param(_token(_claims(aud=None)), id="no audience"),
        pytest.param(_token(_claims(sub=None)), id="no subject"),
        pytest.param(_token(kid=None), id="no key id"),
        pytest.param(_token(kid="unknown"), id="unknown key id"),
        pytest.param(_token(alg="RS512"), id="algorithm outside the list"),
        pytest.param(_token(alg="PS256"), id="algorithm other than the key's"),
        pytest.param(_token(key="shared-secret-of-enough-length-000", alg="HS256"), id="hmac"),
        pytest.param(jwt.encode(_claims(), None, algorithm="none", headers={"kid": "k1"}), id="alg none"),
        pytest.param(_token()[:-8] + "AAAAAAAA", id="altered signature"),
        pytest.param("not-a-token", id="not a token"),
    ],
)
def test_a_token_that_does_not_verify_is_refused(token):
    with pytest.raises(SignInError):
        Provider().verifier().verify(token, JWKS)


@pytest.mark.covers("T-128", "SC-01")
def test_hmac_with_the_public_key_as_the_secret_is_refused():
    public = RSA_KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    head = _b64(json.dumps({"alg": "HS256", "kid": "k1", "typ": "JWT"}).encode())
    signing_input = f"{head}.{_b64(json.dumps(_claims()).encode())}"
    # PyJWT refuses to sign with a PEM key, so the attacker's HMAC is made with the standard library.
    forged = f"{signing_input}.{_b64(hmac.new(public, signing_input.encode(), hashlib.sha256).digest())}"
    with pytest.raises(SignInError, match="algorithm"):
        Provider().verifier().verify(forged, JWKS)


@pytest.mark.covers("T-128", "SC-01")
def test_weak_and_encryption_keys_are_never_used():
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)  # noqa: S505 - deliberately weak, to be refused
    with pytest.warns(jwt.InsecureKeyLengthWarning):
        token = _token(key=weak)
    with pytest.raises(SignInError):
        Provider(_jwk(weak, "k1")).verifier().verify(token, JWKS)
    with pytest.raises(SignInError, match="unknown key"):
        Provider(_jwk(RSA_KEY, "k1", use="enc"), _jwk(OTHER_KEY, "k2")).verifier().verify(_token(), JWKS)


@pytest.mark.covers("T-128", "SC-01")
def test_rotated_keys_are_refetched_at_a_limited_rate_and_withdrawn_keys_expire():
    provider = Provider()
    verifier = provider.verifier()
    verifier.verify(_token(), JWKS)
    provider.keys = [_jwk(OTHER_KEY, "k2")]
    rotated = _token(key=OTHER_KEY, kid="k2")
    for _ in range(3):
        with pytest.raises(SignInError, match="unknown key"):
            verifier.verify(rotated, JWKS)
    assert provider.fetches == 1  # unknown key IDs cannot make the app hammer the provider
    provider.now = 61
    assert verifier.verify(rotated, JWKS)["sub"] == "user-1" and provider.fetches == 2
    provider.now = 61 + 3600
    provider.keys = [_jwk(RSA_KEY, "k3")]
    with pytest.raises(SignInError, match="unknown key"):
        verifier.verify(rotated, JWKS)


@pytest.mark.covers("T-128", "SC-01")
@pytest.mark.parametrize(
    ("status", "body"),
    [(500, b"{}"), (200, b"<html>"), (200, b"[]"), (200, b'{"keys": []}'), (302, b"")],
)
def test_sign_in_is_denied_when_the_keys_cannot_be_read(status, body):
    provider = Provider()
    provider.status, provider.body = status, body
    with pytest.raises(IdentityProviderError):
        provider.verifier().verify(_token(), JWKS)


@pytest.mark.covers("T-128", "SC-01")
def test_insecure_endpoints_and_unreadable_token_responses_are_refused():
    for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        provider = Provider()
        provider.metadata = {name: "http://idp.example/x"}
        oidc = OidcProvider(ISSUER, CLIENT, SECRET, provider.http, provider.verifier())
        with pytest.raises(IdentityProviderError, match="insecure"):
            oidc.exchange("c", "v", "r")
    provider = Provider()
    provider.token = b"<html>"
    oidc = OidcProvider(ISSUER, CLIENT, SECRET, provider.http, provider.verifier())
    with pytest.raises(IdentityProviderError):
        oidc.exchange("c", "v", "r")


def _oidc_settings(**changes):
    values = {
        "identity_backend": "oidc",
        "oidc_issuer": ISSUER,
        "oidc_client_id": CLIENT,
        "oidc_client_secret": SECRET,
        "oidc_redirect_uri": "https://testserver/auth/callback",
        "role_groups": "merchandiser=retail-merch",
    }
    return load_settings(**{**values, **changes})


@pytest.mark.covers("T-128", "SC-01", "FR-ASK-04")
def test_wiring_needs_the_callback_address_and_https_outside_local_and_ci(harness):
    assert isinstance(wiring._identity(_oidc_settings(), harness.clock), OidcProvider)
    local = _oidc_settings(oidc_issuer="http://localhost:8091", oidc_redirect_uri=None)
    assert isinstance(wiring._identity(local, harness.clock), OidcProvider)
    with pytest.raises(ConfigError, match="MA_OIDC_REDIRECT_URI"):
        wiring._identity(_oidc_settings(environment="dev", oidc_redirect_uri=None), harness.clock)
    with pytest.raises(ConfigError, match="https"):
        wiring._identity(_oidc_settings(environment="dev", oidc_issuer="http://idp.internal"), harness.clock)


@pytest.mark.covers("T-128", "SC-01", "SC-02", "FR-ASK-04", "completeSignIn")
@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({}, 302),
        ({"nonce": "of-another-sign-in"}, 400),
        ({"aud": "another-client"}, 400),
        ({"groups": ["unrelated"]}, 403),
        ({"groups": "retail-merch-interns"}, 403),
    ],
)
def test_sign_in_through_the_app_with_a_real_verifier(harness, monkeypatch, changes, status):
    provider = Provider()
    settings = _oidc_settings()
    monkeypatch.setattr(wiring.httpx, "Client", lambda **kwargs: provider.http)
    app = create_app(settings)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        started = client.get("/auth/login")
        asked = parse_qs(urlsplit(started.headers["location"]).query)
        claims = {"nonce": asked["nonce"][0], "groups": ["retail-merch"], **changes}
        provider.token = _token(_claims(**claims))
        done = client.get("/auth/callback", params={"code": "c", "state": asked["state"][0]})
    assert done.status_code == status, done.text
