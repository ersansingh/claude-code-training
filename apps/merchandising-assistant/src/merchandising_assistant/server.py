"""Container entry point of the web workload: uvicorn with the settings' TLS files.

Two things the plain ``uvicorn`` command line gets wrong for this app. The access log would
record the sign-in callback with its authorisation code, so it is off. And the callback URL
the API specification allows (``code``, ``error`` and ``state`` of up to 4,096 characters
each) does not fit uvicorn's default request limit.

Implements: T-140, T-141, FR-ASK-04, SC-27, SC-30
"""

from __future__ import annotations

from typing import Any

import uvicorn

from merchandising_assistant.config import PROTECTED, Settings, load_settings
from merchandising_assistant.domain.errors import ConfigError

APP = "merchandising_assistant.api.app:create_app"
# Three values of 4,096 characters, each up to three bytes per character when percent-encoded,
# plus headers. A load balancer in front has its own limit (ALB: 16 KB for the request line).
MAX_REQUEST_HEAD_BYTES = 65_536


def server_options(settings: Settings) -> dict[str, Any]:
    """Keyword arguments for ``uvicorn.run``; HTTPS when a certificate and key are configured."""
    certificate, key = settings.tls_cert_file, settings.tls_key_file
    if (certificate is None) != (key is None):
        raise ConfigError("invalid configuration: MA_TLS_CERT_FILE and MA_TLS_KEY_FILE go together")
    if certificate is None and settings.environment in PROTECTED:
        raise ConfigError("MA_TLS_CERT_FILE and MA_TLS_KEY_FILE are required")
    options: dict[str, Any] = {
        "host": "0.0.0.0",  # noqa: S104 - inside a container, reached through the Service only
        "port": 8000,
        "http": "h11",  # the limit below is an h11 setting, so the parser must not vary
        "h11_max_incomplete_event_size": MAX_REQUEST_HEAD_BYTES,
        "access_log": False,
        "timeout_graceful_shutdown": 25,
    }
    if certificate is not None:
        options["ssl_certfile"], options["ssl_keyfile"] = str(certificate), str(key)
    return options


def main() -> None:
    uvicorn.run(APP, factory=True, **server_options(load_settings()))


if __name__ == "__main__":
    main()
