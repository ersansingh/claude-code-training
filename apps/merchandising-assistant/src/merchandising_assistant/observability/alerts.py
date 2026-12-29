"""Alerts to the data steward: dataset, check and count, never a record value (FR-DQ-06).

Implements: T-122, FR-DQ-06, NFR-13, SC-30, SC-31
"""

from __future__ import annotations

import json
import logging
from typing import Any

from common_logging import log_event
from merchandising_assistant.domain.records import Alert
from merchandising_assistant.ports import AlertSink

_log = logging.getLogger(__name__)


class LogAlertSink:
    def send(self, alert: Alert) -> None:
        log_event(
            _log,
            "alert",
            logging.WARNING,
            kind=alert.kind,
            dataset=alert.dataset,
            check=alert.check,
            count=alert.count,
        )


class MemoryAlertSink:
    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.alerts.append(alert)


class SnsAlertSink:
    """``client`` is any object with boto3's ``publish``. A failed send is logged, not raised."""

    def __init__(self, client: Any, topic_arn: str, fallback: AlertSink | None = None) -> None:
        self._client, self._topic = client, topic_arn
        self._log_sink = fallback or LogAlertSink()

    def send(self, alert: Alert) -> None:
        self._log_sink.send(alert)
        body = {
            "kind": alert.kind,
            "dataset": alert.dataset,
            "check": alert.check,
            "count": alert.count,
            "at": alert.at.isoformat(),
        }
        try:
            self._client.publish(
                TopicArn=self._topic, Subject=f"merchandising {alert.kind}", Message=json.dumps(body, sort_keys=True)
            )
        except Exception as exc:  # an alerting outage must not undo or repeat a publication
            log_event(_log, "alert_send_failed", logging.ERROR, kind=alert.kind, reason_codes=[type(exc).__name__])
