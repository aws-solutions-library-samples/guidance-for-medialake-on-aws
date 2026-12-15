"""Shared test setup for the Collections domain test suite.

The Collections Lambdas run with ``backend/src/collections`` as their code root, so the modules
use bare imports (``from domain.models import ...``, ``from infra.repositories import ...``).
This conftest reproduces that layout at test time by putting ``backend/src``,
``backend/src/collections`` and ``backend/src/collections/api`` on ``sys.path``.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

# Fail-fast environment variables read at import time.
os.environ.setdefault("COLLECTIONS_TABLE_NAME", "test-collections-api")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_src = Path(__file__).resolve().parents[2] / "src"
_collections_src = _src / "collections"
_collections_api = _collections_src / "api"

for _p in (str(_src), str(_collections_src), str(_collections_api)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from .support import Clock, create_collections_table  # noqa: E402


@pytest.fixture
def dynamodb():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        create_collections_table(resource)
        # moto's in-memory table is not safe under concurrent calls, while real DynamoDB makes
        # every call atomic. One lock per call gives the same guarantee and still lets the
        # concurrency tests interleave whole repository operations.
        lock = threading.RLock()
        events = resource.meta.client.meta.events

        def _acquire(**_):
            lock.acquire()

        def _release(**_):
            lock.release()

        events.register("before-call.dynamodb", _acquire)
        events.register("after-call.dynamodb", _release)
        yield resource


@pytest.fixture
def clock() -> Clock:
    return Clock()


# --- collection service fixtures ---

from infra.repositories import CollectionRepository  # noqa: E402

from .service_support import (  # noqa: E402
    FakeDepth,
    FakeScheduler,
    FakeSearcher,
    build_service,
)
from .support import TABLE_NAME, TENANT  # noqa: E402


@pytest.fixture
def repo(dynamodb, clock):
    return CollectionRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


@pytest.fixture
def searcher():
    return FakeSearcher()


@pytest.fixture
def depth():
    return FakeDepth()


@pytest.fixture
def scheduler():
    return FakeScheduler()


@pytest.fixture
def service(repo, searcher, depth, scheduler):
    return build_service(repo, searcher, depth, scheduler)
