"""Fixtures for the ``modelctl-api`` route tests (tasks 1.0c, 1.5).

The full ``handler`` runs (the real ``api_middleware`` builds the request context from
the authorizer claims, so the in-handler permission re-assertion is exercised) against a
moto ``models-runtime`` table created from the same :data:`TABLE_DEFINITION` CDK uses.

adds the seams a mutation needs, each swapped through:mod:`...api.deps`:

* ``clock`` — a settable instant (preview expiry, ULID ages);
* ``worker`` — a fake ``deploy_model`` invoker recording every command it is handed
  (delete-version, uninstall and retry);
* ``builds`` — a fake ``modelctl-build`` starter recording every execution input (install
  and upgrade hand off to the build state machine, task 1.1a);
* ``audit`` — the audit sink, recording every event;
* ``settings`` — a nonprod deployment that opts into the ``experimental``
  ``sagemaker-async`` driver (``models.runtime.experimental_drivers``);
* ``packages`` — a package tree holding the shipped MOSS manifest at ``1.0.0`` and the same
  manifest re-versioned ``1.1.0`` (the upgrade target);
* the production driver registry, whose ``sagemaker-async`` control adapter runs its own
  ``validate`` at preview time (pure; no AWS call).
"""

from __future__ import annotations

import copy
import json
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
import yaml
from moto import mock_aws

os.environ.setdefault("MODELS_RUNTIME_TABLE_NAME", "ml-dev-models-runtime")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "modelctl-api")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "modelctl")

from models.runtime.api import deps  # noqa: E402
from models.runtime.api import handler as api_handler  # noqa: E402
from models.runtime.driver_registry import load_registry  # noqa: E402
from models.runtime.infra.runtime_table import RuntimeTable  # noqa: E402
from models.runtime.infra.table_schema import create_table_kwargs  # noqa: E402
from models.runtime.packages import DirectoryPackageCatalog  # noqa: E402

from .. import state_builders as b  # noqa: E402
from ..paths import MOSS_MANIFEST, REAL_REGISTRY, REPO_ROOT  # noqa: E402

TABLE = os.environ["MODELS_RUNTIME_TABLE_NAME"]

#: Platform administrator: ``platform.*:*`` satisfies every ``platform.*`` scope.
PLATFORM_ADMIN = "platform.*:*"
#: Tenant administrator: ``*:*`` must NEVER satisfy a ``platform.*`` scope (carve-out).
TENANT_ADMIN = "*:*"
#: The authenticated user every request runs as.
USER_ID = "u-1"

MOSS_ID = "moss-transcribe-diarize-0-9b"
#: The lambda-container package the task 4.3 placement tests install.
STUB_ID = "audio-stub-echo-serverless"
V1, V2 = "1.0.0", "1.1.0"


class _AtomicCalls:
    """A DynamoDB client whose every call is atomic, as each DynamoDB request is.

    moto is not thread-safe: it applies a transaction by snapshotting the table and
    restoring the snapshot when a condition fails (so two threads transacting at once can
    erase each other's committed writes) and a read can iterate a table another thread is
    writing. DynamoDB does neither. Serializing each *call* (never a sequence of calls)
    keeps the concurrency tests about the adapter's conditions, not about moto.
    """

    def __init__(self, client: Any) -> None:
        self._client = client
        self._lock = threading.RLock()

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                return attr(*args, **kwargs)

        return call


@pytest.fixture()
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeTable]:
    """A moto runtime table holding ``home``, wired in as ``deps.runtime_table()``."""
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(TABLE))
        repo = RuntimeTable(TABLE, client=_AtomicCalls(client))
        repo.put_location(b.home(), expected_record_version=None)
        monkeypatch.setattr(deps, "runtime_table", lambda: repo)
        yield repo


@pytest.fixture()
def lambda_context() -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "ml-dev-modelctl-api"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:eu-west-1:123456789012:function:modelctl-api"
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 30000
    return ctx


@pytest.fixture()
def invoke(lambda_context: MagicMock) -> Callable[..., dict[str, Any]]:
    """``invoke(method, path, *, permissions, body=None, key=None, query=None)``.

    Returns ``{statusCode, body, raw}``. ``key`` is sent as the ``Idempotency-Key`` header.
    """

    def _invoke(
        method: str,
        path: str,
        *,
        permissions: str,
        body: Mapping[str, Any] | None = None,
        key: str | None = None,
        query: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["Idempotency-Key"] = key
        event = {
            "httpMethod": method,
            "path": path,
            "resource": path,
            "pathParameters": None,
            "queryStringParameters": dict(query) if query else None,
            "headers": headers,
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "v1",
                "requestId": "test-request-id",
                "identity": {"sourceIp": "127.0.0.1"},
                "httpMethod": method,
                "path": path,
                "resourcePath": path,
                "authorizer": {
                    "claims": {
                        "sub": USER_ID,
                        "custom:tenant_id": "PLATFORM",
                        "custom:permissions": permissions,
                        "cognito:groups": "",
                    }
                },
            },
            "stageVariables": None,
        }
        resp = api_handler.handler(event, lambda_context)
        raw = resp.get("body") or ""
        return {
            "statusCode": resp["statusCode"],
            "body": json.loads(raw) if raw else {},
            "raw": raw,
        }

    return _invoke


# ---------------------------------------------------------------------------
# seams
# ---------------------------------------------------------------------------


@dataclass
class Clock:
    now: datetime = b.NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> datetime:
        self.now = self.now + delta
        return self.now


@dataclass
class FakeWorker:
    """Records every ``deploy_model`` command; ``fail`` makes the next hand-off fail."""

    commands: list[dict[str, Any]] = field(default_factory=list)
    fail: bool = False

    def invoke(self, command: Mapping[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("lambda:Invoke throttled")
        self.commands.append(dict(command))


@dataclass
class FakeBuilds:
    """Records every ``modelctl-build`` input; ``fail`` makes the next start fail."""

    started: list[dict[str, Any]] = field(default_factory=list)
    fail: bool = False

    def start(self, request: Mapping[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("states:StartExecution throttled")
        self.started.append(dict(request))


@dataclass
class RecordingAudit:
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def emit(self, detail_type: str, detail: Mapping[str, Any]) -> None:
        self.events.append((detail_type, dict(detail)))

    def of(self, detail_type: str) -> list[dict[str, Any]]:
        return [d for t, d in self.events if t == detail_type]


class FakeOffering:
    """Regional instance offering: ``unavailable`` types are not offered, all others are."""

    def __init__(self) -> None:
        self.unavailable: set[str] = set()
        #: endpoint-quota headroom per type; types not listed are unknown (None)
        self.free: dict[str, int] = {}

    def offered(self, instance_types: list[str]) -> dict[str, bool | None]:
        return {t: t not in self.unavailable for t in instance_types}

    def headroom(self, instance_types: list[str]) -> dict[str, int | None]:
        return {t: self.free.get(t) for t in instance_types}


class FakePricing:
    def __init__(self) -> None:
        self.rates: dict[str, float] = {"ml.g6e.xlarge": 2.6992, "ml.g6.2xlarge": 1.36413}

    def hourly_rate(self, instance_type: str, *, region: str | None = None) -> float | None:
        return self.rates.get(f"{region}:{instance_type}", self.rates.get(instance_type))

    #: USD per GB-month by kind, and per GB between regions (recorded 2026-11-17).
    storage: dict[str, float] = {"bundle": 0.023, "image": 0.10}  # noqa: RUF012
    transfer: dict[tuple[str, str], float] = {}  # noqa: RUF012

    def storage_rate(self, kind: str, *, region: str | None = None) -> float | None:
        return self.storage.get(kind)

    def transfer_rate(self, from_region: str, to_region: str) -> float | None:
        if from_region == to_region:
            return 0.0
        return self.transfer.get((from_region, to_region), 0.02)


@pytest.fixture(autouse=True)
def pricing(monkeypatch: pytest.MonkeyPatch) -> FakePricing:
    """Never reach the Price List from a test."""
    f = FakePricing()
    monkeypatch.setattr(deps, "instance_pricing", lambda: f)
    return f


class FakeImageSizes:
    def __init__(self) -> None:
        self.sizes: dict[str, int] = {}

    def size_bytes(self, image_uri: str) -> int | None:
        return self.sizes.get(image_uri)


@pytest.fixture(autouse=True)
def image_sizes(monkeypatch: pytest.MonkeyPatch) -> FakeImageSizes:
    """Never reach ECR from a test; every image size is unknown unless a test sets it."""
    f = FakeImageSizes()
    monkeypatch.setattr(deps, "image_sizes", lambda: f)
    return f


class FakeLocationQuotas:
    """``reports[location_id]``: the agent's quota report; absent locations are unknown."""

    def __init__(self) -> None:
        self.reports: dict[str, list[dict]] = {}
        self.asked: list[tuple[str, list[str]]] = []

    def check(self, location_id: str, instance_types: list[str]) -> list[dict] | None:
        self.asked.append((location_id, instance_types))
        return self.reports.get(location_id)


@pytest.fixture(autouse=True)
def location_quotas(monkeypatch: pytest.MonkeyPatch) -> FakeLocationQuotas:
    """Never reach a location from a test."""
    f = FakeLocationQuotas()
    monkeypatch.setattr(deps, "location_quotas", lambda: f)
    return f


@pytest.fixture(autouse=True)
def offering(monkeypatch: pytest.MonkeyPatch) -> FakeOffering:
    """Never reach Service Quotas from a test; every instance type is offered by default."""
    f = FakeOffering()
    monkeypatch.setattr(deps, "instance_offering", lambda: f)
    return f


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(deps, "clock", c)
    return c


@pytest.fixture()
def worker(monkeypatch: pytest.MonkeyPatch) -> FakeWorker:
    w = FakeWorker()
    monkeypatch.setattr(deps, "invoker", lambda: w)
    return w


@pytest.fixture()
def builds(monkeypatch: pytest.MonkeyPatch) -> FakeBuilds:
    f = FakeBuilds()
    monkeypatch.setattr(deps, "build_starter", lambda: f)
    return f


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> RecordingAudit:
    a = RecordingAudit()
    monkeypatch.setattr(deps, "audit", lambda: a)
    return a


@pytest.fixture()
def nonprod(monkeypatch: pytest.MonkeyPatch) -> None:
    """``sagemaker-async`` is ``experimental``: nonprod and named in the flag."""
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv(deps.EXPERIMENTAL_DRIVERS_ENV, "sagemaker-async")


@pytest.fixture(scope="session")
def package_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The shipped MOSS manifest at 1.0.0, and the same release re-versioned 1.1.0."""
    root = tmp_path_factory.mktemp("packages")
    data = yaml.safe_load(MOSS_MANIFEST.read_text(encoding="utf-8"))
    for version in (V1, V2):
        doc = copy.deepcopy(data)
        doc["metadata"]["version"] = version
        target = root / MOSS_ID / version / "manifest.yaml"
        target.parent.mkdir(parents=True)
        target.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    # A lambda-container package: the weightless serverless echo stub.
    stub = REPO_ROOT / "extensions" / "models" / STUB_ID / "1.0.0" / "manifest.yaml"
    (root / STUB_ID / "1.0.0").mkdir(parents=True)
    (root / STUB_ID / "1.0.0" / "manifest.yaml").write_text(
        stub.read_text(encoding="utf-8"), encoding="utf-8"
    )
    return root


@pytest.fixture()
def runtime_api(
    table: RuntimeTable,
    clock: Clock,
    worker: FakeWorker,
    builds: FakeBuilds,
    audit: RecordingAudit,
    nonprod: None,
    package_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> RuntimeTable:
    """Everything a task 1.5 route needs, on the production driver registry."""
    registry = load_registry(REAL_REGISTRY)
    monkeypatch.setattr(deps, "registry", lambda: registry)
    catalog = DirectoryPackageCatalog(package_root, registry)
    monkeypatch.setattr(deps, "packages", lambda: catalog)
    return table
