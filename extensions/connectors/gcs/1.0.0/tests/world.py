"""Test doubles: an in-memory Google (the token service and one bucket with generations), the
connectors table and landing bucket (moto), a recording platform, queues and Lambda client.

``FakeGoogle`` is the ``session`` of :class:`gcs_api.GcsApi` and :class:`gcs_auth.GcsAuth`: it
answers ``request(method, url, **kw)`` the way Google's two services do, so the real
signing, retry and paging code runs. No network is used.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

import boto3
from shared_utilities.checksum import digest_of

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
PK = "TENANT#t-1#CONNECTOR#c-1"
TENANT_ID = "t-1"
CONNECTOR_ID = "0a1b2c3d-1111-2222-3333-444455556666"
SHORT_ID = "0a1b2c3d"
PROJECT_ID = "my-media-project"
PROJECT_NUMBER = "123456789012"
BUCKET = "customer-media"
LANDING = "landing-bucket"
AUDIENCE = (
    f"//iam.googleapis.com/projects/{PROJECT_NUMBER}/locations/global/"
    f"workloadIdentityPools/medialake-{SHORT_ID}/providers/medialake-aws"
)
STS = "https://sts.googleapis.com/v1/token"
STORAGE = "https://storage.googleapis.com/storage/v1"


def config(**overrides: Any) -> str:
    return json.dumps(
        {
            "projectId": PROJECT_ID,
            "projectNumber": PROJECT_NUMBER,
            "sourceBucket": BUCKET,
            "fullSyncSchedule": "daily",
            "maxCopyRuns": 8,
            **overrides,
        }
    )


def connectors_table() -> Any:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName="connectors",
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class AtomicTable:
    """The table with every call serialized, as DynamoDB applies a write (moto does not): the
    copy engine writes parts from several threads."""

    def __init__(self, table: Any) -> None:
        import threading

        self._table = table
        self._lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._table, name)
        if not callable(attr):
            return attr

        def locked(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                return attr(*args, **kwargs)

        return locked


class FakeResponse:
    def __init__(
        self,
        status: int = 200,
        body: Any = None,
        headers: dict[str, str] | None = None,
        data: bytes = b"",
    ) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self._data = data
        self.closed = False

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        for i in range(0, len(self._data), 7):
            yield self._data[i : i + 7]

    def close(self) -> None:
        self.closed = True


def crc32c_b64(data: bytes) -> str:
    return base64.b64encode(bytes.fromhex(digest_of("crc32c", data))).decode()


class FakeGoogle:
    """Google's token service and one bucket, as ``session.request`` answers them."""

    def __init__(self, bucket: str = BUCKET) -> None:
        self.bucket = bucket
        #: ``{name: [(generation, data, content_type), ...]}``, the last one is live. Only the
        #: live generation is served (the bucket keeps no versions).
        self.live: dict[str, tuple[int, bytes, str]] = {}
        self._generation = 1_734_561_234_000_000
        self.calls: list[dict[str, Any]] = []
        self.tokens: list[str] = []
        self.valid_token = ""
        self.token_lifetime = 3600
        #: Statuses to answer the next storage calls with, before the real answer.
        self.storage_faults: list[int | tuple[int, dict[str, str]]] = []
        self.sts_status = 200
        self.sts_faults: list[int] = []
        self.subject_tokens: list[dict[str, Any]] = []
        self.sts_bodies: list[dict[str, Any]] = []
        self.list_denied = False
        self.crc_override: str | None = None
        self.change_on_media: int | None = None
        self.media_reads = 0

    # ------------------------------------------------------------------ objects

    def put(self, name: str, data: bytes = b"data", content_type: str = "video/mp4") -> str:
        self._generation += 1
        self.live[name] = (self._generation, data, content_type)
        return str(self._generation)

    def delete(self, name: str) -> None:
        self.live.pop(name, None)

    def resource(self, name: str) -> dict[str, str]:
        generation, data, content_type = self.live[name]
        return {
            "name": name,
            "generation": str(generation),
            "size": str(len(data)),
            "crc32c": self.crc_override or crc32c_b64(data),
            "updated": "2026-12-19T01:02:03.456Z",
            "contentType": content_type,
        }

    def expire_token(self) -> None:
        """Google stops accepting the current token (a revoked or expired one)."""
        self.valid_token = ""

    # ------------------------------------------------------------------ HTTP

    def request(self, method: str, url: str, **kw: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kw})
        if url == STS:
            return self._sts(kw.get("json") or {})
        return self._storage(method, url, kw)

    def _sts(self, body: dict[str, Any]) -> FakeResponse:
        self.sts_bodies.append(body)
        if self.sts_faults:
            return FakeResponse(self.sts_faults.pop(0), {"error": "x"})
        if self.sts_status != 200:
            return FakeResponse(self.sts_status, {"error": "invalid_grant"})
        subject = json.loads(unquote(body["subject_token"]))
        self.subject_tokens.append(subject)
        self.valid_token = f"ya29.tok-{len(self.tokens) + 1}"
        self.tokens.append(self.valid_token)
        return FakeResponse(
            200,
            {
                "access_token": self.valid_token,
                "expires_in": self.token_lifetime,
                "token_type": "Bearer",
            },
        )

    def _storage(self, method: str, url: str, kw: dict[str, Any]) -> FakeResponse:
        headers = kw.get("headers") or {}
        if headers.get("Authorization") != f"Bearer {self.valid_token}" or not self.valid_token:
            return FakeResponse(401, {"error": {"code": 401}})
        if self.storage_faults:
            fault = self.storage_faults.pop(0)
            status, extra = fault if isinstance(fault, tuple) else (fault, {})
            return FakeResponse(status, {"error": {"code": status}}, extra)
        path = urlsplit(url).path
        params = kw.get("params") or {}
        listing = re.fullmatch(r"/storage/v1/b/([^/]+)/o", path)
        if listing:
            return self._list(listing.group(1), params)
        one = re.fullmatch(r"/storage/v1/b/([^/]+)/o/(.+)", path)
        if not one:
            return FakeResponse(404, {})
        if unquote(one.group(1)) != self.bucket:
            return FakeResponse(404, {})
        name = unquote(one.group(2))
        if params.get("alt") == "media":
            return self._media(name, params, headers)
        if name not in self.live:
            return FakeResponse(404, {"error": {"code": 404}})
        return FakeResponse(200, self.resource(name))

    def _list(self, bucket: str, params: dict[str, Any]) -> FakeResponse:
        if unquote(bucket) != self.bucket:
            return FakeResponse(404, {"error": {"code": 404}})
        if self.list_denied:
            return FakeResponse(403, {"error": {"code": 403}})
        names = sorted(self.live)
        size = int(params.get("maxResults") or 1000)
        start = int(params["pageToken"]) if params.get("pageToken") else 0
        page = names[start : start + size]
        body: dict[str, Any] = {"items": [self.resource(n) for n in page]}
        if start + size < len(names):
            body["nextPageToken"] = str(start + size)
        return FakeResponse(200, body)

    def _media(self, name: str, params: dict[str, Any], headers: dict[str, str]) -> FakeResponse:
        self.media_reads += 1
        current = self.live.get(name)
        if current is None or str(current[0]) != str(params.get("generation")):
            return FakeResponse(404, {"error": {"code": 404}})
        if self.change_on_media is not None and self.media_reads >= self.change_on_media:
            self.change_on_media = None  # once
            self.put(name, b"changed under the copy")
            return FakeResponse(404, {"error": {"code": 404}})
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", headers.get("Range", ""))
        data = current[1]
        if match:
            start, last = int(match.group(1)), int(match.group(2))
            return FakeResponse(206, None, {}, data[start : last + 1])
        return FakeResponse(200, None, {}, data)


class FakePlatform:
    def __init__(self) -> None:
        self.connector_id = CONNECTOR_ID
        self.tenant_id = TENANT_ID
        self.assets: dict[str, str] = {}
        self.facts: list[tuple[str, dict[str, Any]]] = []
        self.reports: list[dict[str, Any]] = []
        self.facts_answer = "ok"

    def find_asset(self, root_id: str, key: str) -> str | None:
        assert root_id == CONNECTOR_ID, "the asset is found under the connector's own root"
        return self.assets.get(key)

    def put_source_facts(self, asset_id: str, facts: dict[str, Any]) -> str:
        self.facts.append((asset_id, facts))
        return self.facts_answer

    def report_sync(self, sync_id: str, **body: Any) -> None:
        self.reports.append({"sync_id": sync_id, **body})


class FakeSqs:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any], int]] = []

    def send_message(self, *, QueueUrl, MessageBody, MessageAttributes, DelaySeconds=0):  # noqa: N803
        assert MessageAttributes["tenant_id"]["StringValue"] == TENANT_ID
        self.sent.append((QueueUrl, json.loads(MessageBody), DelaySeconds))

    def of(self, url: str) -> list[dict[str, Any]]:
        return [m for u, m, _ in self.sent if u == url]


class FakeLambda:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def invoke(self, **kw: Any) -> None:
        self.calls.append(json.loads(kw["Payload"]))


def hint_record(
    name: str,
    *,
    event_type: str = "OBJECT_FINALIZE",
    bucket: str = BUCKET,
    message_id: str = "1001",
    overwritten_by: str | None = None,
    generation: str = "1734561234000001",
) -> dict[str, Any]:
    """One hooks-queue record, as the webhooks service writes a ``gcs.notification``."""
    hint: dict[str, Any] = {
        "eventType": event_type,
        "bucket": bucket,
        "name": name,
        "generation": generation,
        "overwrittenByGeneration": overwritten_by,
        "eventTime": "2026-12-19T01:02:03Z",
        "messageId": message_id,
    }
    body = {
        "v": 1,
        "kind": "gcs.notification",
        "deliveryId": "d-1",
        "endpointId": "e-1",
        "tenantId": TENANT_ID,
        "connectorId": CONNECTOR_ID,
        "receivedAt": "2026-12-19T01:02:04Z",
        "hint": hint,
    }
    return {"eventSource": "aws:sqs", "messageId": f"sqs-{message_id}", "body": json.dumps(body)}
