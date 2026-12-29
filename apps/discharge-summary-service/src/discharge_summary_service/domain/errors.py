"""Errors of the service. Their text names settings, rules and IDs, never a value or clinical text.

Implements: T-206, T-209, SC-27
"""

from __future__ import annotations


class ServiceError(Exception):
    """Base of every error this service raises on purpose."""


class ConfigError(ServiceError):
    """The service must not start. The message names the variable, never its value."""
