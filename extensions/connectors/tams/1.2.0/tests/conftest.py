"""Fixtures: a moto connectors table and a worker wired to an in-memory store."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "tams-connector-test")

from handler import Worker  # noqa: E402
from moto import mock_aws  # noqa: E402

from tests._store import (  # noqa: E402
    CONFIG,
    DEPLOYMENT,
    NOW,
    PK,
    RecordingPlatform,
    connectors_table,
)


@pytest.fixture
def table() -> Iterator[Any]:
    with mock_aws():
        yield connectors_table()


@pytest.fixture
def platform() -> RecordingPlatform:
    return RecordingPlatform()


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(NOW)


@pytest.fixture
def make_worker(table, platform, clock) -> Callable[..., Worker]:
    def make(store: Any, *, config: str | None = CONFIG, **kwargs: Any) -> Worker:
        return Worker(
            table=table,
            pk=PK,
            connector_config=config,
            platform=platform,  # type: ignore[arg-type]
            client_factory=kwargs.pop("client_factory", lambda _config: store),
            client_cache={},
            now=clock,
            **{"deployment": DEPLOYMENT, **kwargs},
        )

    return make
