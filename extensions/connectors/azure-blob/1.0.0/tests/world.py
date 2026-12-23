"""Test doubles: an in-memory Azure (Entra's token endpoint and one container of Blob Storage),
a fake AWS STS, the connectors table and landing bucket (moto), a recording platform, queues
and Lambda client.

``FakeAzure`` is the ``session`` of :class:`azure_api.AzureApi` and :class:`azure_auth.AzureAuth`:
it answers ``request(method, url, **kw)`` the way Entra and Blob Storage do, so the real
sign-in, retry, paging and XML code runs. No network is used.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

import boto3
from requests.structures import CaseInsensitiveDict

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
PK = "TENANT#t-1#CONNECTOR#c-1"
TENANT_ID = "t-1"
CONNECTOR_ID = "0a1b2c3d-1111-2222-3333-444455556666"
SHORT_ID = "0a1b2c3d"
DIRECTORY = "11111111-2222-3333-4444-555555555555"
CLIENT_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
ACCOUNT = "mediaaccount"
CONTAINER = "customer-media"
SOURCE = f"{ACCOUNT}/{CONTAINER}"
LANDING = "landing-bucket"
HOST = f"{ACCOUNT}.blob.core.windows.net"
TOKEN_URL = f"https://login.microsoftonline.com/{DIRECTORY}/oauth2/v2.0/token"


def config(**overrides: Any) -> str:
    return json.dumps(
        {
            "tenantId": DIRECTORY,
            "storageAccount": ACCOUNT,
            "container": CONTAINER,
            "clientId": CLIENT_ID,
            "fullSyncSchedule": "daily",
            "maxCopyRuns": 8,
            **{k: v for k, v in overrides.items() if v is not None},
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
        self.headers = CaseInsensitiveDict(headers or {})
        self._data = data
        self.closed = False

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        for i in range(0, len(self._data), 4096):
            yield self._data[i : i + 4096]

    def close(self) -> None:
        self.closed = True


def md5_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()


class Blob:
    def __init__(
        self,
        *,
        etag: str,
        version_id: str | None,
        data: bytes,
        content_type: str,
        md5: bool,
        blob_type: str,
        tier: str | None,
        is_dir: bool,
    ) -> None:
        self.etag = etag
        self.version_id = version_id
        self.data = data
        self.content_type = content_type
        self.md5 = md5
        self.blob_type = blob_type
        self.tier = tier
        self.is_dir = is_dir
        self.modified = "Sat, 19 Dec 2026 01:02:03 GMT"


class FakeAzure:
    """Entra's token endpoint and one container, as ``session.request`` answers them."""

    def __init__(self, *, versioned: bool = False) -> None:
        self.versioned = versioned
        #: ``{name: Blob}``: the live blob. ``history``: ``{(name, version_id): Blob}``.
        self.live: dict[str, Blob] = {}
        self.history: dict[tuple[str, str], Blob] = {}
        self._counter = 0
        self.calls: list[dict[str, Any]] = []
        self.tokens: list[str] = []
        self.valid_token = ""
        self.token_lifetime = 3599
        #: Statuses to answer the next Blob Storage calls with, before the real answer.
        self.storage_faults: list[int | tuple[int, dict[str, str]]] = []
        self.entra_status = 200
        self.entra_error_codes: list[int] = [70021]
        self.entra_faults: list[int] = []
        self.entra_forms: list[dict[str, Any]] = []
        #: AWS tokens the fake STS issued: Entra accepts only these as the assertion.
        self.valid_assertions: set[str] = set()
        self.list_denied = False
        #: The most blobs a listing page holds, whatever the request asks (a short page).
        self.max_page: int | None = None
        #: A ``Content-MD5`` (base64) to state for every blob instead of the true one.
        self.md5_override: str | None = None
        self.container = CONTAINER
        #: Replace the list answer with these bytes (a malformed or hostile page).
        self.raw_listing: bytes | None = None
        self.change_on_read: int | None = None
        self.reads = 0
        self.read_requests: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ blobs

    def put(
        self,
        name: str,
        data: bytes = b"data",
        content_type: str = "video/mp4",
        *,
        md5: bool = True,
        blob_type: str = "BlockBlob",
        tier: str | None = None,
        is_dir: bool = False,
    ) -> str:
        """Write the blob (a new ETag, and a new version when the account keeps versions).
        Answers the worker's view of its version (the version id, else the ETag)."""
        self._counter += 1
        etag = f"0x8DC{self._counter:012X}"
        version_id = f"2026-12-19T01:02:{self._counter % 60:02d}.{self._counter:07d}Z"
        blob = Blob(
            etag=etag,
            version_id=version_id if self.versioned else None,
            data=data,
            content_type=content_type,
            md5=md5,
            blob_type=blob_type,
            tier=tier,
            is_dir=is_dir,
        )
        self.live[name] = blob
        if self.versioned:
            self.history[(name, version_id)] = blob
        return version_id if self.versioned else etag

    def delete(self, name: str) -> None:
        self.live.pop(name, None)

    def expire_token(self) -> None:
        """Blob Storage stops accepting the current token (a revoked or expired one)."""
        self.valid_token = ""

    # ------------------------------------------------------------------ HTTP

    def request(self, method: str, url: str, **kw: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kw})
        if url == TOKEN_URL:
            return self._entra(kw.get("data") or {})
        return self._storage(method, url, kw)

    def _entra(self, form: dict[str, Any]) -> FakeResponse:
        self.entra_forms.append(dict(form))
        if self.entra_faults:
            return FakeResponse(self.entra_faults.pop(0), {"error": "temporarily_unavailable"})
        if self.entra_status != 200:
            return FakeResponse(
                self.entra_status,
                {"error": "invalid_client", "error_codes": self.entra_error_codes},
            )
        if (
            form.get("client_id") != CLIENT_ID
            or form.get("client_assertion") not in self.valid_assertions
            or form.get("grant_type") != "client_credentials"
            or form.get("scope") != "https://storage.azure.com/.default"
            or form.get("client_assertion_type")
            != "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        ):
            return FakeResponse(401, {"error": "invalid_client", "error_codes": [700016]})
        self.valid_token = f"eyJ.access-{len(self.tokens) + 1}"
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
        headers = CaseInsensitiveDict(kw.get("headers") or {})
        if not self.valid_token or headers.get("Authorization") != f"Bearer {self.valid_token}":
            return FakeResponse(401, {"error": "auth"})
        assert headers.get("x-ms-version") == "2024-11-04", "the service version is pinned"
        if self.storage_faults:
            fault = self.storage_faults.pop(0)
            status, extra = fault if isinstance(fault, tuple) else (fault, {})
            return FakeResponse(status, None, extra)
        parts = urlsplit(url)
        assert parts.hostname == HOST, "the account's blob endpoint"
        segments = parts.path.split("/", 2)
        container = unquote(segments[1])
        if container != self.container:
            return FakeResponse(404, None, {"x-ms-error-code": "ContainerNotFound"})
        params = kw.get("params") or {}
        if len(segments) == 2 or segments[2] == "":
            return self._list(params)
        name = unquote(segments[2])
        if method == "HEAD":
            blob = self.live.get(name)
            return self._properties(blob) if blob else FakeResponse(404)
        return self._read(name, params, headers)

    def _properties(self, blob: Blob) -> FakeResponse:
        headers = {
            "ETag": f'"{blob.etag}"',
            "Content-Length": str(len(blob.data)),
            "Content-Type": blob.content_type,
            "Last-Modified": blob.modified,
            "x-ms-blob-type": blob.blob_type,
        }
        if blob.version_id:
            headers["x-ms-version-id"] = blob.version_id
        if blob.md5:
            headers["Content-MD5"] = self.md5_of(blob)
        if blob.tier:
            headers["x-ms-access-tier"] = blob.tier
        if blob.is_dir:
            headers["x-ms-meta-hdi_isfolder"] = "true"
        return FakeResponse(200, None, headers)

    def md5_of(self, blob: Blob) -> str:
        """The ``Content-MD5`` Azure states (a wrong one when a test says so)."""
        return self.md5_override or md5_b64(blob.data)

    def _list(self, params: dict[str, Any]) -> FakeResponse:
        assert params.get("restype") == "container" and params.get("comp") == "list"
        if self.list_denied:
            return FakeResponse(403, None, {"x-ms-error-code": "AuthorizationPermissionMismatch"})
        if self.raw_listing is not None:
            return FakeResponse(200, None, {}, self.raw_listing)
        names = sorted(self.live)
        size = int(params.get("maxresults") or 5000)
        if self.max_page is not None:
            size = min(size, self.max_page)
        start = int(params["marker"]) if params.get("marker") else 0
        page = names[start : start + size]
        nxt = str(start + size) if start + size < len(names) else ""
        return FakeResponse(200, None, {}, listing_xml(self, page, nxt))

    def _read(self, name: str, params: dict[str, Any], headers: Any) -> FakeResponse:
        self.reads += 1
        self.read_requests.append({"name": name, "params": dict(params), "headers": dict(headers)})
        version = params.get("versionid")
        if version:
            blob = self.history.get((name, version))
        else:
            blob = self.live.get(name)
            if blob is not None and headers.get("If-Match") != f'"{blob.etag}"':
                return FakeResponse(412, None, {"x-ms-error-code": "ConditionNotMet"})
        if blob is None:
            return FakeResponse(404, None, {"x-ms-error-code": "BlobNotFound"})
        if self.change_on_read is not None and self.reads >= self.change_on_read:
            self.change_on_read = None  # once
            self.put(name, b"changed under the copy")
            if not version:
                return FakeResponse(412, None, {"x-ms-error-code": "ConditionNotMet"})
            # A pinned version is still readable after an overwrite: the old bytes are served.
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", headers.get("x-ms-range", ""))
        if match:
            start, last = int(match.group(1)), int(match.group(2))
            return FakeResponse(206, None, {}, blob.data[start : last + 1])
        return FakeResponse(200, None, {}, blob.data)


def listing_xml(azure: FakeAzure, names: list[str], marker: str) -> bytes:
    """One List Blobs page, as Azure writes it (``Etag`` without quotes)."""
    out = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f'<EnumerationResults ServiceEndpoint="https://{HOST}/" ContainerName="{azure.container}">',
        "<Blobs>",
    ]
    for name in names:
        blob = azure.live[name]
        out.append("<Blob>")
        out.append(f"<Name>{escape(name)}</Name>")
        if blob.version_id:
            out.append(
                f"<VersionId>{blob.version_id}</VersionId><IsCurrentVersion>true</IsCurrentVersion>"
            )
        out.append("<Properties>")
        out.append(f"<Last-Modified>{blob.modified}</Last-Modified>")
        out.append(f"<Etag>{blob.etag}</Etag>")
        out.append(f"<Content-Length>{len(blob.data)}</Content-Length>")
        out.append(f"<Content-Type>{blob.content_type}</Content-Type>")
        out.append(f"<Content-MD5>{azure.md5_of(blob) if blob.md5 else ''}</Content-MD5>")
        out.append(f"<BlobType>{blob.blob_type}</BlobType>")
        if blob.tier:
            out.append(f"<AccessTier>{blob.tier}</AccessTier>")
        if blob.is_dir:
            out.append("<ResourceType>directory</ResourceType>")
        out.append("</Properties></Blob>")
    out.append("</Blobs>")
    out.append(f"<NextMarker>{marker}</NextMarker>")
    out.append("</EnumerationResults>")
    return "".join(out).encode("utf-8")


class FakeSts:
    """The regional STS client: ``get_web_identity_token`` as the API reference names it."""

    def __init__(self, azure: FakeAzure) -> None:
        self.azure = azure
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None
        self.count = 0

    def get_web_identity_token(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(kw)
        if self.error is not None:
            raise self.error
        self.count += 1
        token = f"aws.web.identity.{self.count}"
        self.azure.valid_assertions.add(token)
        return {"WebIdentityToken": token, "Expiration": NOW}


class OldSts:
    """An SDK that predates the operation: the method is not there."""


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


def blob_url(
    name: str,
    *,
    account: str = ACCOUNT,
    container: str = CONTAINER,
) -> str:
    """A blob's address as Event Grid sends it: the name as it is, not percent-encoded
    (seen on a real account for a space, ``#``, ``?`` and ``%``)."""
    return f"https://{account}.blob.core.windows.net/{container}/{name}"


def hint_record(
    name: str = "raw/clip.mxf",
    *,
    event_type: str = "Microsoft.Storage.BlobCreated",
    url: str | None = None,
    event_id: str = "e-1001",
    account: str = ACCOUNT,
    container: str = CONTAINER,
) -> dict[str, Any]:
    """One hooks-queue record, as the webhooks service writes an ``azure.notification``."""
    hint = {
        "eventType": event_type,
        "url": url or blob_url(name, account=account, container=container),
        "eTag": "0x8DC000000001",
        "sequencer": "00000000000000000000000000012345",
        "eventTime": "2026-12-19T01:02:03Z",
        "eventId": event_id,
        "blobType": "BlockBlob",
        "contentLength": 4,
    }
    body = {
        "v": 1,
        "kind": "azure.notification",
        "deliveryId": "d-1",
        "endpointId": "e-1",
        "tenantId": TENANT_ID,
        "connectorId": CONNECTOR_ID,
        "receivedAt": "2026-12-19T01:02:04Z",
        "hint": hint,
    }
    return {"eventSource": "aws:sqs", "messageId": f"sqs-{event_id}", "body": json.dumps(body)}
