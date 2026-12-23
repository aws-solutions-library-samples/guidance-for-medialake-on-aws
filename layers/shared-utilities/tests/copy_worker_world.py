"""Test doubles for the copying-worker core: an in-memory object store with generations,
a recording platform, recording queues, and the connectors table and landing bucket under
moto. A sibling helper of the ``test_copy_worker_*`` modules (not a package)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from shared_utilities.checksum import Checksum, digest_of
from shared_utilities.copy_worker.errors import ObjectGone, SignInLost
from shared_utilities.copy_worker.objects import Ctx
from shared_utilities.copy_worker.settings import Settings
from shared_utilities.copy_worker.state import Rows
from shared_utilities.copy_worker.store import AccessCheck, ObjectFacts
from shared_utilities.remote_copy.source import SourceChanged

PK = "TENANT#t-1#CONNECTOR#c-1"
CONNECTOR_ID = "c-1"
LANDING = "landing-bucket"
SOURCE = "customer-bucket"
START = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.t = START

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **delta: float) -> None:
        self.t = self.t + timedelta(**delta)


class MemoryStore:
    """A bucket with object generations. ``put`` makes a new generation, ``delete`` removes
    the live object."""

    def __init__(self, page_size: int = 1000) -> None:
        self.objects: dict[str, tuple[int, bytes, str]] = {}
        self._generation = 1_000
        self.page_size = page_size
        self.describes: list[str] = []
        self.listed_pages = 0
        self.reads: list[tuple[str, int, int]] = []
        self.fail_describe: Exception | None = None
        self.fail_list: Exception | None = None
        self.change_on_read: int | None = None
        self.wrong_checksum = False
        #: Objects the store says cannot be copied, by name: the reason code.
        self.skips: dict[str, str] = {}
        #: A store that gives no checksum at all.
        self.no_checksum = False
        #: The checksum the store gives: ``crc32c`` (a transfer check) or a content hash.
        self.checksum_algorithm = "crc32c"
        self.access: list[AccessCheck] = [
            AccessCheck("sign_in", "pass"),
            AccessCheck("read", "pass"),
        ]
        #: A store that keeps old generations readable after an overwrite or a delete.
        self.keeps_versions = False
        self.history: dict[tuple[str, str], bytes] = {}
        self._lock = threading.Lock()

    def put(self, name: str, data: bytes = b"data", content_type: str = "video/mp4") -> str:
        self._generation += 1
        self.objects[name] = (self._generation, data, content_type)
        self.history[(name, str(self._generation))] = data
        return str(self._generation)

    def delete(self, name: str) -> None:
        self.objects.pop(name, None)

    def _facts(self, name: str) -> ObjectFacts:
        generation, data, content_type = self.objects[name]
        algorithm = self.checksum_algorithm
        value = "0" * 8 if self.wrong_checksum else digest_of(algorithm, data)
        return ObjectFacts(
            name=name,
            version=str(generation),
            size=len(data),
            checksum=None if self.no_checksum else Checksum(algorithm, value),
            skip_reason=self.skips.get(name),
            modified="2026-12-19T01:02:03.000Z",
            content_type=content_type,
        )

    # ObjectStore ---------------------------------------------------------

    def describe(self, name: str) -> ObjectFacts | None:
        self.describes.append(name)
        if self.fail_describe is not None:
            raise self.fail_describe
        return self._facts(name) if name in self.objects else None

    def list_page(self, token: str | None) -> tuple[list[ObjectFacts], str | None]:
        if self.fail_list is not None:
            raise self.fail_list
        self.listed_pages += 1
        names = sorted(self.objects)
        start = int(token) if token else 0
        page = names[start : start + self.page_size]
        following = start + self.page_size
        return [self._facts(n) for n in page], (str(following) if following < len(names) else None)

    def read_range(self, facts: ObjectFacts, start: int, end: int) -> Iterator[bytes]:
        with self._lock:
            self.reads.append((facts.name, start, end))
            count = len(self.reads)
        current = self.objects.get(facts.name)
        kept = self.history.get((facts.name, facts.version)) if self.keeps_versions else None
        if kept is None and (
            current is None
            or str(current[0]) != facts.version
            or (self.change_on_read is not None and count >= self.change_on_read)
        ):
            raise SourceChanged("changed")
        data = kept if kept is not None else current[1]
        for i in range(start, end, 1024 * 1024):
            yield data[i : min(i + 1024 * 1024, end)]

    def check_access(self) -> list[AccessCheck]:
        return list(self.access)


class FakePlatform:
    def __init__(self) -> None:
        self.connector_id = CONNECTOR_ID
        self.tenant_id = "t-1"
        self.assets: dict[str, str] = {}
        self.facts: list[tuple[str, dict[str, Any]]] = []
        self.reports: list[dict[str, Any]] = []
        self.facts_answer = "ok"
        self.lookups: list[tuple[str, str]] = []

    def find_asset(self, root_id: str, key: str) -> str | None:
        self.lookups.append((root_id, key))
        return self.assets.get(key)

    def put_source_facts(self, asset_id: str, facts: dict[str, Any]) -> str:
        self.facts.append((asset_id, facts))
        return self.facts_answer

    def report_sync(self, sync_id: str, **body: Any) -> None:
        self.reports.append({"sync_id": sync_id, **body})


class AtomicTable:
    """The table with every call serialized, as DynamoDB applies a write (moto does not)."""

    def __init__(self, table: Any) -> None:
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


def make_aws() -> tuple[Any, Any]:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=LANDING)
    table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
    return s3, AtomicTable(table)


@dataclass
class World:
    s3: Any
    table: Any
    rows: Rows
    store: MemoryStore
    platform: FakePlatform
    clock: Clock
    settings: Settings
    copies: list[tuple[dict[str, Any], int]] = field(default_factory=list)
    reports: list[tuple[dict[str, Any], int]] = field(default_factory=list)
    continued: list[str] = field(default_factory=list)

    def ctx(self) -> Ctx:
        return Ctx(
            rows=self.rows,
            store=self.store,
            settings=self.settings,
            send_copy=lambda m, d: self.copies.append((m, d)),
            send_report=lambda m, d: self.reports.append((m, d)),
            connector_id=CONNECTOR_ID,
            now=self.clock,
        )


def make_world(s3: Any, table: Any, **settings: Any) -> World:
    return World(
        s3=s3,
        table=table,
        rows=Rows(table, PK),
        store=MemoryStore(),
        platform=FakePlatform(),
        clock=Clock(),
        settings=Settings(source=SOURCE, **settings),
    )


__all__ = [
    "CONNECTOR_ID",
    "LANDING",
    "PK",
    "SOURCE",
    "ObjectGone",
    "SignInLost",
    "World",
    "make_aws",
    "make_world",
]
