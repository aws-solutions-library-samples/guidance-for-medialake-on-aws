"""Webhook-mode test doubles: the hooks FIFO queue and the key secret (moto), and a worker
wired to them, the in-memory store and a recorded gate."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import boto3
from shared_utilities.live_sources.metrics import LiveSourceMetrics
from shared_utilities.tams import FakeTamsClient
from state import WEBHOOK_SK, WebhookRow, load_webhook_row, save_webhook_row
from webhook import HooksEnv

from tests._store import PK, WRITE_INTEGRATION

QUEUE_NAME = "mlake-test-connector-c1-hooks.fifo"
ENDPOINT_URL = "https://hooks.example.test/v1/hooks/whk_abcdefghijklmnopqrstuvwxyz234567"
KEY = "k" * 64
#: Webhook mode, with the write integration the cut-store tests name.
WEBHOOK_CONFIG = json.dumps(
    {
        "integrationId": "int-1",
        "completeAfterSeconds": 3600,
        "ingestMode": "webhook",
        "reconcileIntervalMinutes": 5,
        "writeIntegrationId": WRITE_INTEGRATION,
    }
)
TAGS = {
    "medialake.deployment": "mlake-test",
    "medialake.tenant_id": "t-1",
    "medialake.connector_id": "c-1",
    "medialake.role": "connector-webhook",
}


class Emitted:
    """The EMF documents a worker wrote."""

    def __init__(self) -> None:
        self.docs: list[dict] = []

    def __call__(self, line: str) -> None:
        self.docs.append(json.loads(line))

    def values(self, name: str, **dimensions: str) -> list:
        return [
            doc[name]
            for doc in self.docs
            if name in doc and all(doc.get(k) == v for k, v in dimensions.items())
        ]


class Gate:
    """The hooks ingress as an anonymous client sees it."""

    def __init__(self, status: int = 401, body: Any = None) -> None:
        self.status = status
        self.body = {"error": "unauthorized"} if body is None else body
        self.calls: list[str] = []

    def __call__(self, url: str) -> tuple[int, Any]:
        self.calls.append(url)
        return self.status, self.body


@dataclass
class Hooked:
    worker: Any
    store: FakeTamsClient
    sqs: Any
    secrets: Any
    queue_url: str
    secret_arn: str
    emitted: Emitted
    gate: Gate
    table: Any
    lam: Any = None
    sleeps: list[float] = field(default_factory=list)

    def messages(self) -> list[dict]:
        """Every message on the queue, oldest first (received and deleted)."""
        out: list[dict] = []
        while True:
            got = self.sqs.receive_message(
                QueueUrl=self.queue_url,
                MaxNumberOfMessages=10,
                AttributeNames=["All"],
            ).get("Messages", [])
            if not got:
                return out
            for message in got:
                out.append(
                    {
                        "body": json.loads(message["Body"]),
                        "group": message["Attributes"].get("MessageGroupId"),
                        "dedupe": message["Attributes"].get("MessageDeduplicationId"),
                    }
                )
                self.sqs.delete_message(
                    QueueUrl=self.queue_url, ReceiptHandle=message["ReceiptHandle"]
                )

    def row(self) -> WebhookRow | None:
        return load_webhook_row(self.table, PK)

    def key(self) -> str:
        return json.loads(self.secrets.get_secret_value(SecretId=self.secret_arn)["SecretString"])[
            "value"
        ]


def make_hooked(
    make_worker: Any,
    table: Any,
    store: FakeTamsClient,
    *,
    queue: bool = True,
    config: str = WEBHOOK_CONFIG,
    gate: Gate | None = None,
    write_store: FakeTamsClient | None = None,
    secrets: Any = None,
    **kwargs: Any,
) -> Hooked:
    """A webhook-mode worker (call inside ``mock_aws``, which the ``table`` fixture is)."""
    sqs = boto3.client("sqs", region_name="us-east-1")
    queue_url = sqs.create_queue(
        QueueName=QUEUE_NAME,
        Attributes={"FifoQueue": "true", "ContentBasedDeduplication": "false"},
    )["QueueUrl"]
    real_secrets = boto3.client("secretsmanager", region_name="us-east-1")
    secret_arn = real_secrets.create_secret(
        Name="mlake-test/t-1/connector/c-1/webhook-key", SecretString=json.dumps({"value": KEY})
    )["ARN"]
    emitted = Emitted()
    gate = gate or Gate()
    hooked = Hooked(
        worker=None,
        store=store,
        sqs=sqs,
        secrets=real_secrets,
        queue_url=queue_url,
        secret_arn=secret_arn,
        emitted=emitted,
        gate=gate,
        table=table,
    )
    factory = kwargs.pop("client_factory", None)
    bounded = kwargs.pop("bounded_client_factory", None) or (lambda _config: write_store or store)
    if factory is None and write_store is not None:

        def factory(config):
            return write_store if "tams-api/write" in config.scope else store

    hooked.worker = make_worker(
        store,
        config=config,
        metrics=LiveSourceMetrics("c-1", write=emitted),
        hooks_env=HooksEnv(
            queue_url=queue_url if queue else None,
            secret_arn=secret_arn,
            endpoint_url=ENDPOINT_URL,
        ),
        sqs_client=sqs,
        secrets_client=secrets or real_secrets,
        gate=gate,
        sleep=hooked.sleeps.append,
        bounded_client_factory=bounded,
        **({"client_factory": factory} if factory is not None else {}),
        **kwargs,
    )
    return hooked


def put_row(table: Any, row: WebhookRow) -> None:
    """Seed the ``WEBHOOK#`` row as if committed."""
    table.delete_item(Key={"PK": PK, "SK": WEBHOOK_SK})
    save_webhook_row(table, PK, row, expected_state=None)


def sqs_event(*bodies: dict, start: int = 1) -> dict:
    """An event source mapping batch of hooks-queue messages."""
    return {
        "Records": [
            {
                "messageId": f"m-{start + index}",
                "receiptHandle": f"rh-{start + index}",
                "body": json.dumps(body),
                "eventSource": "aws:sqs",
                "attributes": {"MessageGroupId": "c-1"},
            }
            for index, body in enumerate(bodies)
        ]
    }


class Context:
    """The Lambda context ``notify`` reads its time budget from."""

    def __init__(self, remaining_ms: list[int] | int = 60_000) -> None:
        self._remaining = remaining_ms
        self.aws_request_id = "req-1"

    def get_remaining_time_in_millis(self) -> int:
        if isinstance(self._remaining, list):
            return self._remaining.pop(0) if len(self._remaining) > 1 else self._remaining[0]
        return self._remaining


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")
