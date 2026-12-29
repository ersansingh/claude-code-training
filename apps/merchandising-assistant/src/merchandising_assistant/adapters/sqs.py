"""S3 event queue on SQS. The queue's redrive policy moves poison messages to the DLQ.

``client`` is any object with boto3's SQS methods. Proven only against a fake client.

Implements: T-117, SC-08
"""

from __future__ import annotations

from typing import Any

from merchandising_assistant.ports import QueueMessage


class SqsQueue:
    def __init__(self, client: Any, url: str) -> None:
        self._client, self._url = client, url
        self._receipts: dict[str, str] = {}

    def receive(self) -> list[QueueMessage]:
        reply = self._client.receive_message(
            QueueUrl=self._url,
            MaxNumberOfMessages=10,
            WaitTimeSeconds=1,
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        )
        messages = []
        for item in reply.get("Messages", []):
            self._receipts[item["MessageId"]] = item["ReceiptHandle"]
            count = int(item.get("Attributes", {}).get("ApproximateReceiveCount", 1))
            messages.append(QueueMessage(item["MessageId"], item["Body"], count))
        return messages

    def delete(self, message_id: str) -> None:
        self._client.delete_message(QueueUrl=self._url, ReceiptHandle=self._receipts.pop(message_id))

    def dead_letter(self, message_id: str) -> None:
        # Left undeleted on purpose: the redrive policy moves it after its maximum receives.
        self._receipts.pop(message_id, None)
