"""Test fixtures: a fake HTTP session and, until the shared layer ships it, a local copy
of ``shared_utilities.remote_copy.source`` (the ByteSource interface from the brief).

The copy is installed only when the real module cannot be imported, so once the shared
layer has it, the real one is used and this stub is inert.
"""

from __future__ import annotations

import importlib
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

import pytest

from tests.fakes import FakeSession


def _install_remote_copy_stub() -> None:
    try:
        importlib.import_module("shared_utilities.remote_copy.source")
        return
    except ImportError:
        pass

    @dataclass(frozen=True)
    class SourceObject:
        ref: str
        version_id: str
        size: int
        name: str
        sha1: str | None = None

    class SourceChanged(Exception):
        """The object's version changed while it was being copied."""

    class ByteSource(Protocol):
        def describe(self, ref: str) -> SourceObject: ...
        def read_range(self, obj: SourceObject, start: int, end: int) -> Iterator[bytes]: ...

    shared = importlib.import_module("shared_utilities")
    pkg = types.ModuleType("shared_utilities.remote_copy")
    pkg.__path__ = []  # mark as a package
    mod = types.ModuleType("shared_utilities.remote_copy.source")
    mod.SourceObject, mod.SourceChanged, mod.ByteSource = SourceObject, SourceChanged, ByteSource
    pkg.source = mod
    shared.remote_copy = pkg
    sys.modules["shared_utilities.remote_copy"] = pkg
    sys.modules["shared_utilities.remote_copy.source"] = mod


_install_remote_copy_stub()


class Env:
    """Records sleeps, hands out a token that changes when refreshed."""

    def __init__(self):
        self.sleeps: list[float] = []
        self.refreshes = 0
        self.token = "tok-1"

    def provider(self):
        return self.token

    def refresh(self):
        self.refreshes += 1
        self.token = f"tok-{self.refreshes + 1}"


@pytest.fixture
def env():
    return Env()


@pytest.fixture
def make_client(env):
    from box_api import BoxClient

    def _make(*responses, **kw):
        session = FakeSession(*responses)
        kw.setdefault("sleep", env.sleeps.append)
        kw.setdefault("rng", lambda: 0.5)
        client = BoxClient(env.provider, env.refresh, session=session, **kw)
        return client, session

    return _make


# ---------------------------------------------------------------------------- worker harness

import os  # noqa: E402

# One region for the whole test run, whatever the build host is in. Found building in
# ca-central-1 (2026-12-17): CodeBuild sets AWS_REGION there, the moto table was made in
# us-east-1 (from AWS_DEFAULT_REGION), the handler looked in ca-central-1, and three
# tests failed with ResourceNotFoundException. Tests only; handler.zip is unchanged.
os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
os.environ["AWS_REGION"] = "us-east-1"
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "box-connector-test")

from collections.abc import Callable  # noqa: E402
from typing import Any  # noqa: E402

from moto import mock_aws  # noqa: E402

from tests import world  # noqa: E402


@pytest.fixture
def table() -> Iterator[Any]:
    with mock_aws():
        yield world.connectors_table()


@pytest.fixture
def box() -> world.FakeBox:
    return world.FakeBox()


@pytest.fixture
def platform() -> world.RecordingPlatform:
    return world.RecordingPlatform()


@pytest.fixture
def sqs() -> world.FakeSqs:
    return world.FakeSqs()


@pytest.fixture
def lam() -> world.FakeLambda:
    return world.FakeLambda()


@pytest.fixture
def make_worker(table, box, platform, sqs, lam) -> Callable[..., Any]:
    from handler import Worker

    def make(*, config: str = world.CONFIG, **kwargs: Any) -> Any:
        return Worker(
            table=table,
            pk=world.PK,
            connector_config=config,
            platform=platform,
            lambda_client=lam,
            function_name="box-worker",
            sqs_client=sqs,
            copy_queue_url="https://sqs.test/copy",
            report_queue_url="https://sqs.test/report",
            client_factory=lambda _platform, _settings: box,
            now=lambda: world.NOW,
            **kwargs,
        )

    return make
