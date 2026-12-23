"""Fixtures: the connector's worker wired to an in-memory Azure, moto and recording queues."""

from __future__ import annotations

import functools
from datetime import timedelta
from typing import Any

import azure_api
import azure_auth
import azure_store
import boto3
import config as cfg
import hooks
import pytest
from moto import mock_aws
from shared_utilities.copy_worker import hints
from shared_utilities.copy_worker.copy_run import CopyRun
from shared_utilities.copy_worker.report_run import ReportRun
from shared_utilities.copy_worker.state import Rows
from shared_utilities.copy_worker.worker import Worker
from shared_utilities.remote_copy import copy_to_s3

from tests.world import (
    ACCOUNT,
    CONNECTOR_ID,
    CONTAINER,
    DIRECTORY,
    LANDING,
    NOW,
    PK,
    AtomicTable,
    FakeAzure,
    FakeLambda,
    FakePlatform,
    FakeSqs,
    FakeSts,
    config,
    connectors_table,
)

COPY_Q = "copy-q"
REPORT_Q = "report-q"
PART = 5 * 1024 * 1024


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self):
        return self.t

    def advance(self, **delta: float) -> None:
        self.t = self.t + timedelta(**delta)


class Env:
    """Everything one test needs, and the helpers that play the queues."""

    def __init__(self, s3: Any, table: Any, *, versioned: bool = False) -> None:
        self.s3 = s3
        self.table = table
        self.rows = Rows(table, PK)
        self.azure = FakeAzure(versioned=versioned)
        self.sts = FakeSts(self.azure)
        self.platform = FakePlatform()
        self.sqs = FakeSqs()
        self.lam = FakeLambda()
        self.clock = Clock()
        self.raw_config = config()
        self.sleeps: list[float] = []
        self.copier = functools.partial(copy_to_s3, part_size=PART, parallelism=2)
        #: The seconds of the sign-in's clock (it caches by time, as Entra's token lives).
        self.now = 1_000_000.0

    # ---------------------------------------------------------------- wiring

    def store(self, *_args: Any, **_kw: Any) -> azure_store.AzureStore:
        config_ = cfg.load(self.raw_config)
        auth = self.auth(config_.client_id)
        return azure_store.AzureStore(
            azure_api.AzureApi(
                auth, ACCOUNT, CONTAINER, session=self.azure, sleep=self.sleeps.append
            ),
            auth,
        )

    def auth(self, client_id: str | None) -> azure_auth.AzureAuth:
        """One sign-in per test, so the cache and its refresh are visible across stores."""
        if not hasattr(self, "_auth") or self._auth.client_id != client_id:
            self._auth = azure_auth.AzureAuth(
                tenant_id=DIRECTORY,
                client_id=client_id,
                session=self.azure,
                sts=self.sts,
                region="us-east-1",
                clock=lambda: self.now,
                sleep=self.sleeps.append,
            )
        return self._auth

    def settings(self):
        return cfg.load_settings(self.raw_config)

    def worker(self) -> Worker:
        return Worker(
            table=self.table,
            pk=PK,
            load_settings=self.settings,
            make_store=self.store,
            parse_hint=hooks.parse_hint,
            platform=self.platform,
            lambda_client=self.lam,
            function_name="control",
            sqs_client=self.sqs,
            s3_client=self.s3,
            landing_bucket=LANDING,
            copy_queue_url=COPY_Q,
            report_queue_url=REPORT_Q,
            now=self.clock,
        )

    # ---------------------------------------------------------------- queues

    def _queue(self, url: str) -> list[dict[str, Any]]:
        mine = [m for u, m, _ in self.sqs.sent if u == url]
        self.sqs.sent[:] = [item for item in self.sqs.sent if item[0] != url]
        return mine

    def drain_copies(self, *, limit: int = 20) -> list[str]:
        """Run every queued copy message (and the ones they queue) once, in order."""
        outcomes: list[str] = []
        for _ in range(limit):
            messages = self._queue(COPY_Q)
            if not messages:
                break
            for message in messages:
                run = CopyRun(
                    rows=self.rows,
                    platform=self.platform,
                    settings=self.settings(),
                    store=self.store(),
                    s3=self.s3,
                    bucket=LANDING,
                    send=lambda m, d: self.sqs.sent.append((COPY_Q, m, d)),
                    connector_id=CONNECTOR_ID,
                    source_system="azure-blob",
                    remaining=lambda: 1800.0,
                    now=self.clock,
                    copier=self.copier,
                    send_report=lambda m, d: self.sqs.sent.append((REPORT_Q, m, d)),
                )
                outcomes.append(run.run(message))
        return outcomes

    def drain_reports(self) -> list[str]:
        outcomes: list[str] = []
        for message in self._queue(REPORT_Q):
            run = ReportRun(
                rows=self.rows,
                platform=self.platform,
                settings=self.settings(),
                store=self.store(),
                send=lambda m, d: self.sqs.sent.append((REPORT_Q, m, d)),
                now=self.clock,
            )
            outcomes.append(run.run(message))
        return outcomes

    def hint(self, *records: dict[str, Any]) -> dict[str, Any]:
        return self.worker().handle_hints({"Records": list(records)})

    def landing_object(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=LANDING, Key=key)["Body"].read()

    def landing_keys(self) -> list[str]:
        return [o["Key"] for o in self.s3.list_objects_v2(Bucket=LANDING).get("Contents", [])]


def _make_env(*, versioned: bool):
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=LANDING)
        hints.forget_seen()
        yield Env(s3, AtomicTable(connectors_table()), versioned=versioned)


@pytest.fixture
def env():
    """An account that does not keep versions: a blob's version is its ETag."""
    yield from _make_env(versioned=False)


@pytest.fixture
def venv():
    """An account that keeps versions: a blob's version is its version id."""
    yield from _make_env(versioned=True)


__all__ = ["COPY_Q", "PART", "REPORT_Q", "Env"]
