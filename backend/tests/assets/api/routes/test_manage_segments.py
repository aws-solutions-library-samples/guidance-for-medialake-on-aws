"""Segment plane routes on the chunk-keyed lane (live-source-read-efficiency tasks 2.2/2.3).

Against a moto table with the real ``LaneRepository`` (the fakes are the namespace
config, the schema validator and the run verifier): a write is a range replace or an
append and reaches production or a pending version as the gate decides; an assembly
is staged across calls and committed once; a live lane is written and read by range
only; an edit is checked against the row's digest, never the whole lane; promote,
reject, revert and restore; redaction reaches every image of the lane; the enforcement
order's refusals (404 asset, 404 namespace, 422 grain, 400 caps, 403 four-eyes).
"""

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"
T = "t1"
FILE_ASSET = "a1"  # file-backed: lane time from 0, whole-lane writes allowed
LIVE_ASSET = "a2"  # an open media timeline: range-only lane
ORIGIN_NS = 1_761_200_040_000 * 1_000_000  # the live source's start, on the minute
MIN = 60_000


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", TABLE)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeAssetRepo:
    """The asset-side reads the routes still make: the core row, representations (for the
    duration cap) and whole-grain MetaVersion pins."""

    def __init__(self):
        self.cores = {
            FILE_ASSET: {"asset_id": FILE_ASSET, "entity_type": "asset_core"},
            LIVE_ASSET: {
                "asset_id": LIVE_ASSET,
                "entity_type": "asset_core",
                "media_timeline": {
                    "start": str(ORIGIN_NS),
                    "head": str(ORIGIN_NS + 10 * MIN * 1_000_000),
                    "end": None,
                    "head_updated_at": "2099-01-01T00:00:00Z",
                    "clock": {"kind": "epoch_tai"},
                },
            },
        }
        self.whole_meta_versions: dict[tuple[str, int], dict] = {}

    def find_meta_core(self, tenant_id, asset_id):
        return self.cores.get(asset_id)

    def list_representations(self, tenant_id, asset_id):
        return []

    def get_meta_version(self, tenant_id, asset_id, namespace, n):
        return self.whole_meta_versions.get((namespace, n))


class FakeResolver:
    def __init__(self):
        self.configs: dict[str, dict] = {}

    def segment_ns(self, namespace, **overrides):
        cfg = {
            "write_mode": "direct",
            "confidence_threshold": None,
            "require_compliant": False,
            "versioning_enabled": True,
            "require_distinct_promoter": False,
            "scope": "asset",
            "grain": "segment",
            "schema_bindings": [{"schemaId": "sch-system-segment-transcript", "major": 1}],
        }
        cfg.update(overrides)
        self.configs[namespace] = cfg
        return self

    def refuse(self, namespace, exc):
        self.configs[namespace] = exc
        return self

    def resolve(self, applied_schemas, namespace):
        from shared_utilities.namespace_governance import NamespaceNotGoverned

        cfg = self.configs.get(namespace)
        if cfg is None:
            raise NamespaceNotGoverned(namespace)
        if isinstance(cfg, Exception):
            raise cfg
        return dict(cfg)


class FakeValidator:
    def __init__(self, resolvable=True, editable_fields=("label", "notes"), version=None):
        # A compiled artifact always carries its schema; this one names no field and is open.
        self.artifact = (
            SimpleNamespace(resolved_version=version, compiled_schema={}) if resolvable else None
        )
        self._editable_fields = list(editable_fields)

    def artifact_for_bindings(self, bindings):
        return self.artifact

    def reference_fields_of(self, artifact):
        return []

    def editable_fields_of(self, artifact):
        return sorted(self._editable_fields)

    def editable_field_descriptors_of(self, artifact):
        return [
            {
                "name": name,
                "displayName": name.title(),
                "type": "string",
                "required": False,
                "multiline": False,
                "constraints": {},
                "supported": True,
                "readOnly": False,
            }
            for name in sorted(self._editable_fields)
        ]

    def validate_payload_against_artifact(self, artifact, namespace, payload):
        if payload.get("bad"):
            return [{"field": "bad", "rule": "enum", "message": "value not allowed"}]
        return []


class FakeVerifier:
    def __init__(self, verified=True, eligible=True):
        self._result = SimpleNamespace(
            verified=verified,
            production_eligible=eligible,
            execution_id="exec-1" if verified else None,
            writer_run=None,
        )

    def verify(self, tenant_id, run_id):
        return self._result


def _ctx(principal_type="user", principal_id="u1", user_id="u1"):
    ctx = MagicMock()
    ctx.tenant_id = T
    ctx.user_id = user_id
    ctx.principal_type = principal_type
    ctx.principal_id = principal_id
    ctx.correlation_id = "req-1"
    return ctx


def _event(method, path, body=None, query_params=None, path_params=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": T, "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _tr(start, duration=1.0):
    return {
        "start_time": {"value": start, "rate": 1.0},
        "duration": {"value": duration, "rate": 1.0},
    }


def _items(starts, text="line", duration=1.0):
    return [{"timeRange": _tr(s, duration), "payload": {"label": f"{text} {s}"}} for s in starts]


def _write_body(starts=(0, 1, 2), namespace="audio.transcript", **kw):
    body = {"namespace": namespace, "items": _items(starts)}
    body.update(kw)
    return body


def _resolve(event):
    from api.handler import handler

    lambda_ctx = MagicMock()
    lambda_ctx.function_name = "test-function"
    lambda_ctx.memory_limit_in_mb = 128
    lambda_ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    lambda_ctx.aws_request_id = "test-request-id"
    result = handler(event, lambda_ctx)
    return result.get("statusCode", 200), json.loads(result.get("body") or "{}")


def _post(asset_id, path, body):
    return _resolve(
        _event(
            "POST", f"/assets/{asset_id}/segments{path}", body, path_params={"asset_id": asset_id}
        )
    )


def _get(asset_id, path="", **query):
    return _resolve(
        _event(
            "GET",
            f"/assets/{asset_id}/segments{path}",
            query_params={k: str(v) for k, v in query.items()},
            path_params={"asset_id": asset_id},
        )
    )


@pytest.fixture
def plane(monkeypatch):
    """A moto table, the real lane repository and the fakes; yields (lanes, resolver)."""
    from shared_utilities.metadata_grants import MetadataGrant

    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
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
        for asset in (FILE_ASSET, LIVE_ASSET):
            ddb.Table(TABLE).put_item(
                Item={
                    "PK": f"TENANT#{T}#ASSET#{asset}",
                    "SK": "META#CORE",
                    "entity_type": "asset_core",
                }
            )
        from infra.lane_repository import LaneRepository

        lanes = LaneRepository(TABLE, dynamodb=ddb)
        resolver = FakeResolver().segment_ns("audio.transcript")
        monkeypatch.setattr("routes.manage_segments._repository", FakeAssetRepo())
        monkeypatch.setattr("routes.manage_segments._lanes", lanes)
        monkeypatch.setattr("routes.manage_segments._write_mode_resolver", resolver)
        monkeypatch.setattr("routes.manage_segments._validator", FakeValidator())
        monkeypatch.setattr("routes.manage_segments._execution_verifier", FakeVerifier())
        monkeypatch.setattr(
            "routes.manage_segments.resolve_effective_grants",
            lambda ctx, **_: [
                MetadataGrant(actions=["write", "promote", "rollback"], namespaces=["*"])
            ],
        )
        yield lanes, resolver


@pytest.fixture
def published(monkeypatch):
    events = []
    monkeypatch.setattr("routes.manage_segments.publish_event", events.append)
    return events


def _event_detail(event) -> dict:
    detail = dataclasses.asdict(event)
    detail.pop("source", None)
    detail.pop("detail_type", None)
    return detail


def _assert_contract_conformant(detail: dict) -> None:
    """Validate against the shipped AssetMetadataUpdated contract, $refs and all."""
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    events_dir = Path(__file__).resolve().parents[5] / "contracts" / "events"
    schema = json.loads((events_dir / "asset-metadata-updated.schema.json").read_text())
    resources = []
    for defs_path in sorted(events_dir.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        resources.append(
            (defs["$id"], Resource.from_contents(defs, default_specification=DRAFT202012))
        )
        resources.append(
            (defs_path.name, Resource.from_contents(defs, default_specification=DRAFT202012))
        )
    registry = Registry().with_resources(resources)
    envelope = {
        "detail-type": "AssetMetadataUpdated",
        "source": "media-lake.assets",
        "detail": detail,
    }
    errors = [
        error.message
        for error in Draft202012Validator(schema, registry=registry).iter_errors(envelope)
    ]
    assert errors == []


# ---------------------------------------------------------------------------
# Write, read, alias map (a file-backed asset: whole-lane writes allowed)
# ---------------------------------------------------------------------------


@patch("routes.manage_segments.get_current_context")
def test_a_write_reaches_production_and_reads_back_with_digests(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    status, body = _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    assert status == 201, body
    data = body["data"]
    assert data["alias"] == "production" and data["committed"] is True and data["changed"] is True
    assert data["version"] == 1 and data["segmentCount"] == 3
    assert data["ranges"] == [{"fromMs": 0, "toMs": 3000}]

    status, body = _get(FILE_ASSET, namespace="audio.transcript")
    assert status == 200
    segs = body["data"]["segments"]
    assert segs["version"] == 1 and segs["alias"] == "production"
    assert [i["startMs"] for i in segs["items"]] == [0, 1000, 2000]
    row = segs["items"][0]
    assert row["timeRange"] == _tr(0) and row["payload"]["label"] == "line 0"
    assert row["digest"] and row["version"] == 1 and row["createdBy"] == "u1"
    # the alias map: one group per lane with its counts
    (group,) = body["data"]["groups"]
    assert group["namespace"] == "audio.transcript"
    assert group["production"] == 1 and group["productionCount"] == 3 and group["pendingCount"] == 0

    written = [
        e for e in published if dataclasses.asdict(e)["detail_type"] == "AssetMetadataUpdated"
    ]
    assert len(written) == 1
    detail = _event_detail(written[0])
    assert detail["meta_version"] == 1 and detail["alias"] == "production"
    assert detail["created_by"] == "u1" and detail.get("created_by_run_id") is None
    _assert_contract_conformant(detail)


@patch("routes.manage_segments.get_current_context")
def test_a_rewrite_replaces_the_lane_as_a_new_version_and_history_reads_the_old(
    mock_ctx, plane, published
):
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    status, body = _post(
        FILE_ASSET,
        "",
        _write_body(
            (0, 5),
        ),
    )
    assert status == 201 and body["data"]["version"] == 2
    _, now = _get(FILE_ASSET, namespace="audio.transcript")
    assert [i["startMs"] for i in now["data"]["segments"]["items"]] == [0, 5000]
    _, then = _get(FILE_ASSET, namespace="audio.transcript", version=1)
    assert [i["startMs"] for i in then["data"]["segments"]["items"]] == [0, 1000, 2000]
    _, diff = _get(FILE_ASSET, "/diff", namespace="audio.transcript", **{"from": 1, "to": 2})
    assert len(diff["data"]["added"]) == 1 and len(diff["data"]["removed"]) == 2
    _, versions = _get(FILE_ASSET, "/versions", namespace="audio.transcript")
    assert [v["version"] for v in versions["data"]["items"]] == [2]  # v1 was an append
    assert versions["data"]["production"] == 2


@patch("routes.manage_segments.get_current_context")
def test_an_identical_write_changes_nothing_and_publishes_nothing(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    published.clear()
    status, body = _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    assert status == 201 and body["data"]["changed"] is False and body["data"]["version"] == 1
    assert published == []


@patch("routes.manage_segments.get_current_context")
def test_one_invalid_item_rejects_everything_with_every_failure_named(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    body = _write_body((0, 1))
    body["items"][1]["payload"]["bad"] = True
    body["items"].append({"timeRange": _tr(2), "payload": {"bad": True}})
    status, out = _post(FILE_ASSET, "", body)
    assert status == 422
    assert out["error"]["code"] == "SEGMENT_VALIDATION_FAILED"
    assert len(out["error"]["validationErrors"]) == 2
    assert published == []
    assert _get(FILE_ASSET, namespace="audio.transcript")[0] == 404  # no lane was created


@patch("routes.manage_segments.get_current_context")
def test_an_assembly_is_staged_across_calls_and_committed_once(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    status, first = _post(FILE_ASSET, "", _write_body((0, 1), commit=False))
    assert (
        status == 201 and first["data"]["alias"] == "open" and first["data"]["committed"] is False
    )
    v = first["data"]["version"]
    status, second = _post(FILE_ASSET, "", _write_body((2, 3), commit=False, version=v))
    assert status == 201 and second["data"]["version"] == v
    assert published == []  # nothing is announced before the commit
    assert _get(FILE_ASSET, namespace="audio.transcript")[1]["data"]["segments"]["items"] == []

    status, committed = _post(
        FILE_ASSET, "/commit", {"namespace": "audio.transcript", "version": v}
    )
    assert status == 200, committed
    assert committed["data"]["alias"] == "production" and committed["data"]["segmentCount"] == 4
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    assert [i["startMs"] for i in read["data"]["segments"]["items"]] == [0, 1000, 2000, 3000]
    assert len(published) == 1

    status, again = _post(FILE_ASSET, "/commit", {"namespace": "audio.transcript", "version": v})
    assert status == 409 and again["error"]["code"] == "SEGMENT_VERSION_NOT_PENDING"


@patch("routes.manage_segments.get_current_context")
def test_an_assembly_left_open_a_day_is_gone(mock_ctx, plane, published, monkeypatch):
    """An open assembly's staged rows carry a one-day TTL; after it, another call and the
    commit answer 410 ASSEMBLY_EXPIRED rather than committing part of the work."""
    import infra.lane_repository as lr

    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    status, first = _post(FILE_ASSET, "", _write_body((0, 1), commit=False))
    assert status == 201
    v = first["data"]["version"]
    # the staged rows and the records expire together, a day out
    staged = lr._pending_rows(lanes, lr.keys.lane_pk(T, FILE_ASSET, "audio.transcript"), v)
    expires = lanes.get_version(T, FILE_ASSET, "audio.transcript", v)["expires_at"]
    assert staged and all(int(i["purge_at"]) == int(expires) for i in staged)
    assert 86_000 < int(expires) - int(lr.time.time()) <= 86_400

    monkeypatch.setattr(lr.time, "time", lambda: float(expires) + 1)
    status, more = _post(FILE_ASSET, "", _write_body((2, 3), commit=False, version=v))
    assert status == 410 and more["error"]["code"] == "ASSEMBLY_EXPIRED"
    status, commit = _post(FILE_ASSET, "/commit", {"namespace": "audio.transcript", "version": v})
    assert status == 410 and commit["error"]["code"] == "ASSEMBLY_EXPIRED"
    assert published == []
    # a fresh assembly is the way on
    status, fresh = _post(FILE_ASSET, "", _write_body((0, 1), commit=False))
    assert status == 201 and fresh["data"]["version"] != v


@patch("routes.manage_segments.get_current_context")
def test_a_held_assembly_stops_expiring(mock_ctx, plane, published, monkeypatch):
    """A gate that holds the commit keeps the version for its reviewer: the TTL goes."""
    import infra.lane_repository as lr

    lanes, resolver = plane
    resolver.segment_ns("audio.transcript", write_mode="review")
    mock_ctx.return_value = _ctx()
    status, first = _post(FILE_ASSET, "", _write_body((0, 1), commit=False))
    assert status == 201
    v = first["data"]["version"]
    status, held = _post(FILE_ASSET, "/commit", {"namespace": "audio.transcript", "version": v})
    assert status == 200 and held["data"]["alias"] == "candidate", held
    assert "expires_at" not in lanes.get_version(T, FILE_ASSET, "audio.transcript", v)
    staged = lr._pending_rows(lanes, lr.keys.lane_pk(T, FILE_ASSET, "audio.transcript"), v)
    assert staged and all("purge_at" not in i for i in staged)
    # a day later the held version still promotes
    monkeypatch.setattr(lr.time, "time", lambda: 9_999_999_999.0)
    status, promoted = _post(
        FILE_ASSET, "/promote", {"namespace": "audio.transcript", "version": v}
    )
    assert status == 200, promoted


@patch("routes.manage_segments.get_current_context")
def test_a_review_namespace_holds_the_write_as_a_pending_version(mock_ctx, plane, published):
    _, resolver = plane
    resolver.segment_ns("audio.transcript", write_mode="review")
    mock_ctx.return_value = _ctx()
    status, body = _post(FILE_ASSET, "", _write_body((0, 1)))
    assert status == 201 and body["data"]["alias"] == "candidate" and body["data"]["committed"]
    p = body["data"]["version"]
    assert _event_detail(published[0])["alias"] == "candidate"

    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    assert read["data"]["segments"]["items"] == []  # production untouched
    assert read["data"]["groups"][0]["pendingCount"] == 1
    assert read["data"]["groups"][0]["candidate"] == p
    _, review = _get(FILE_ASSET, namespace="audio.transcript", alias="candidate")
    assert [i["startMs"] for i in review["data"]["segments"]["items"]] == [0, 1000]
    assert review["data"]["segments"]["version"] == p
    _, pending = _get(FILE_ASSET, "/pending", namespace="audio.transcript")
    assert [i["version"] for i in pending["data"]["items"]] == [p]
    # The pending list is the history projection plus when the version was held.
    held = pending["data"]["items"][0]
    assert held["outcome"] == "pending" and held["segmentCount"] == 2
    assert held["range"] == {"fromMs": 0, "toMs": 2000} and "heldAt" in held

    status, promoted = _post(
        FILE_ASSET, "/promote", {"namespace": "audio.transcript", "version": p}
    )
    assert status == 200, promoted
    assert promoted["data"]["applied"][0]["pendingVersion"] == p
    assert promoted["data"]["production"] == p  # nothing was allocated since: it kept its number
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    assert len(read["data"]["segments"]["items"]) == 2
    assert read["data"]["groups"][0]["pendingCount"] == 0


@patch("routes.manage_segments.get_current_context")
def test_reject_drops_a_pending_version_and_leaves_production_alone(mock_ctx, plane, published):
    _, resolver = plane
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1)))
    status, held = _post(FILE_ASSET, "", _write_body((0, 7), destination="candidate"))
    assert status == 201 and held["data"]["alias"] == "candidate"
    p = held["data"]["version"]
    status, out = _post(FILE_ASSET, "/reject", {"namespace": "audio.transcript", "version": p})
    assert status == 200 and out["data"]["action"] == "rejected"
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    assert [i["startMs"] for i in read["data"]["segments"]["items"]] == [0, 1000]
    status, out = _post(FILE_ASSET, "/promote", {"namespace": "audio.transcript", "version": p})
    assert status == 409 and out["error"]["code"] == "SEGMENT_VERSION_NOT_PENDING"


# ---------------------------------------------------------------------------
# A live source: range-only lane
# ---------------------------------------------------------------------------


def _window(k, starts_in_window=(0, 10, 20, 30), text="w"):
    """A 60 s window at minute k, relative to the timeline start, as the node writes it."""
    base = k * 60
    return {
        "namespace": "audio.transcript",
        "items": _items([base + s for s in starts_in_window], text=text, duration=4.0),
        "replaceRange": {"startSeconds": base, "endSeconds": base + 60},
        "producedBy": {"runId": "run-1"},
    }


@patch("routes.manage_segments.get_current_context")
def test_a_live_lane_is_written_and_read_by_range_only(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    status, out = _post(LIVE_ASSET, "", _write_body((0, 1)))
    assert status == 422 and out["error"]["code"] == "REPLACE_RANGE_REQUIRED"

    for k in range(3):
        status, out = _post(LIVE_ASSET, "", _window(k))
        assert status == 201, out
        assert out["data"]["alias"] == "production" and out["data"]["version"] == k + 1
        assert out["data"]["ranges"] == [{"fromMs": k * 60_000, "toMs": (k + 1) * 60_000}]

    status, out = _get(LIVE_ASSET, namespace="audio.transcript")
    assert status == 400 and out["error"]["code"] == "RANGE_REQUIRED"

    status, out = _get(LIVE_ASSET, namespace="audio.transcript", fromMs=60_000, toMs=120_000)
    assert status == 200, out
    segs = out["data"]["segments"]
    assert [i["startMs"] for i in segs["items"]] == [60_000, 70_000, 80_000, 90_000]
    assert segs["range"] == {"fromMs": 60_000, "toMs": 120_000}
    assert len(segs["chunkRevs"]) == 2  # the range's chunk and the one before (long rows)
    detail = _event_detail(published[0])
    assert detail["created_by_run_id"] == "run-1" and detail.get("created_by") is None
    assert detail["ranges"] == [{"from_ms": 0, "to_ms": 60_000}]  # consumers scope to it
    _assert_contract_conformant(detail)

    # windows are appends: the edit history is empty, the append list has them all
    _, versions = _get(LIVE_ASSET, "/versions", namespace="audio.transcript")
    assert versions["data"]["items"] == [] and versions["data"]["latest"] == 3
    _, appends = _get(LIVE_ASSET, "/versions", namespace="audio.transcript", appends="true")
    assert [v["version"] for v in appends["data"]["items"]] == [3, 2, 1]


@patch("routes.manage_segments.get_current_context")
def test_a_processed_silent_window_is_covered_and_written_once(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    for k in range(2):
        _post(LIVE_ASSET, "", _window(k))
    published.clear()

    status, out = _post(LIVE_ASSET, "", _window(2, starts_in_window=()))
    assert status == 201, out
    assert out["data"]["changed"] is True and out["data"]["version"] == 3
    assert out["data"]["segmentCount"] == 0
    assert out["data"]["ranges"] == [{"fromMs": 120_000, "toMs": 180_000}]
    (event,) = [
        e for e in published if dataclasses.asdict(e)["detail_type"] == "AssetMetadataUpdated"
    ]
    detail = _event_detail(event)
    assert detail["meta_version"] == 3 and detail["segment_count"] == 0
    assert detail["ranges"] == [{"from_ms": 120_000, "to_ms": 180_000}]
    _assert_contract_conformant(detail)
    _, appends = _get(LIVE_ASSET, "/versions", namespace="audio.transcript", appends="true")
    newest = appends["data"]["items"][0]
    assert newest["version"] == 3

    published.clear()
    status, out = _post(LIVE_ASSET, "", _window(2, starts_in_window=()))
    assert status == 201 and out["data"]["changed"] is False and out["data"]["version"] == 3
    assert published == []


@patch("routes.manage_segments.get_current_context")
def test_a_rerun_window_replaces_only_its_range_and_a_held_window_promotes_without_loss(
    mock_ctx, plane, published
):
    mock_ctx.return_value = _ctx()
    for k in range(3):
        _post(LIVE_ASSET, "", _window(k))
    # a re-run of minute 1 with different rows: a replace of that range only
    status, out = _post(LIVE_ASSET, "", _window(1, starts_in_window=(5, 15), text="again"))
    assert status == 201 and out["data"]["version"] == 4
    _, read = _get(LIVE_ASSET, namespace="audio.transcript", fromMs=0, toMs=180_000)
    starts = [i["startMs"] for i in read["data"]["segments"]["items"]]
    assert starts == [0, 10_000, 20_000, 30_000, 65_000, 75_000, 120_000, 130_000, 140_000, 150_000]
    _, versions = _get(LIVE_ASSET, "/versions", namespace="audio.transcript")
    assert [(v["version"], v["kind"]) for v in versions["data"]["items"]] == [(4, "replace")]

    # a window held for review while later windows land: promoting it loses none of them
    status, held = _post(LIVE_ASSET, "", {**_window(3), "destination": "candidate"})
    assert status == 201 and held["data"]["alias"] == "candidate"
    p = held["data"]["version"]
    _post(LIVE_ASSET, "", _window(4))
    _post(LIVE_ASSET, "", _window(5))
    status, promoted = _post(
        LIVE_ASSET, "/promote", {"namespace": "audio.transcript", "version": p}
    )
    assert status == 200, promoted
    assert promoted["data"]["applied"][0]["version"] > p  # it took a fresh number
    _, read = _get(LIVE_ASSET, namespace="audio.transcript", fromMs=180_000, toMs=360_000)
    assert len(read["data"]["segments"]["items"]) == 12  # minutes 3, 4 and 5 all present


@patch("routes.manage_segments.get_current_context")
def test_a_window_item_starting_outside_its_range_is_refused(mock_ctx, plane):
    mock_ctx.return_value = _ctx()
    body = _window(1)
    body["items"].append({"timeRange": _tr(200, 4.0), "payload": {"label": "late"}})
    status, out = _post(LIVE_ASSET, "", body)
    assert status == 422
    assert out["error"]["validationErrors"][0]["rule"] == "replace_range"


# ---------------------------------------------------------------------------
# Edit: one row, checked against its digest
# ---------------------------------------------------------------------------


def _edit(asset_id, row, changes=None, **kw):
    body = {
        "namespace": "audio.transcript",
        "segmentId": row["id"],
        "startMs": row["startMs"],
        "baseDigest": row["digest"],
        "changes": changes or {"label": "updated"},
    }
    body.update(kw)
    return _post(asset_id, "/edit", body)


@patch("routes.manage_segments.get_current_context")
def test_an_edit_changes_one_row_in_place_and_keeps_its_id(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    row = read["data"]["segments"]["items"][1]
    status, out = _edit(FILE_ASSET, row)
    assert status == 201, out
    assert out["data"]["alias"] == "production" and out["data"]["version"] == 2
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    items = read["data"]["segments"]["items"]
    assert [i["payload"]["label"] for i in items] == ["line 0", "updated", "line 2"]
    assert items[1]["id"] == row["id"] and items[1]["version"] == 2 and items[0]["version"] == 1
    _, diff = _get(FILE_ASSET, "/diff", namespace="audio.transcript", **{"from": 1, "to": 2})
    assert [c["id"] if isinstance(c, dict) else c for c in diff["data"]["changed"]] == [row["id"]]


@patch("routes.manage_segments.get_current_context")
def test_an_edit_on_a_changed_row_is_refused_naming_the_range(mock_ctx, plane):
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    row = read["data"]["segments"]["items"][1]
    _edit(FILE_ASSET, row, {"label": "first"})
    status, out = _edit(FILE_ASSET, row, {"label": "second"})  # stale digest
    assert status == 409 and out["error"]["code"] == "SEGMENT_CHUNK_CONFLICT"
    assert out["error"]["details"]["ranges"] == [{"fromMs": 1000, "toMs": 1001}]
    # another row of the same chunk changing is not a conflict for this one
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    other = read["data"]["segments"]["items"][2]
    assert _edit(FILE_ASSET, other, {"label": "fine"})[0] == 201


@patch("routes.manage_segments.get_current_context")
def test_an_edit_of_a_non_editable_field_is_refused_before_anything_is_read(mock_ctx, plane):
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0,)))
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    row = read["data"]["segments"]["items"][0]
    status, out = _edit(FILE_ASSET, row, {"speaker": "S2"})
    assert status == 422 and out["error"]["code"] == "SEGMENT_FIELD_NOT_EDITABLE"
    assert out["error"]["details"]["fields"] == ["speaker"]


# ---------------------------------------------------------------------------
# Revert and restore
# ---------------------------------------------------------------------------


@patch("routes.manage_segments.get_current_context")
def test_revert_undoes_one_version_in_its_range_only(mock_ctx, plane, published):
    mock_ctx.return_value = _ctx()
    for k in range(3):
        _post(LIVE_ASSET, "", _window(k))
    _post(LIVE_ASSET, "", _window(1, starts_in_window=(5, 15), text="again"))  # version 4
    _post(LIVE_ASSET, "", _window(3))  # version 5, after the edit
    status, out = _post(LIVE_ASSET, "/revert", {"namespace": "audio.transcript", "version": 4})
    assert status == 200, out
    assert out["data"]["action"] == "reverted" and out["data"]["production"] == 6
    _, read = _get(LIVE_ASSET, namespace="audio.transcript", fromMs=0, toMs=240_000)
    starts = [i["startMs"] for i in read["data"]["segments"]["items"]]
    assert starts[4:8] == [60_000, 70_000, 80_000, 90_000]  # minute 1 as before version 4
    assert len(starts) == 16  # minute 3, written after, is untouched
    assert _event_detail(published[-1])["action"] == "reverted"


@patch("routes.manage_segments.get_current_context")
def test_restore_sets_a_range_to_its_content_at_a_version(mock_ctx, plane):
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1, 2, 3)))  # v1
    _post(FILE_ASSET, "", _write_body((0, 5)))  # v2: 1, 2, 3 gone, 5 added
    status, out = _post(
        FILE_ASSET,
        "/restore",
        {"namespace": "audio.transcript", "fromMs": 1000, "toMs": 3000, "toVersion": 1},
    )
    assert status == 200, out
    assert out["data"]["production"] == 3
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    assert [i["startMs"] for i in read["data"]["segments"]["items"]] == [0, 1000, 2000, 5000]


@pytest.mark.parametrize(
    "extra",
    [
        {"declaredWriteTargets": ["audio.transcript"]},
        {"producedBy": {"runId": "run-42"}},
        {"producedBy": {"runId": "run-42"}, "declaredWriteTargets": ["audio.transcript"]},
    ],
    ids=["declared-targets", "verified-run", "both"],
)
@pytest.mark.parametrize("principal_type", ["user", "api_key"])
@patch("routes.manage_segments.get_current_context")
def test_non_service_caller_cannot_skip_its_grant(
    mock_ctx, plane, monkeypatch, principal_type, extra
):
    """Body-declared targets or a replayed verified run id never stand in for the grant."""
    lanes, _ = plane
    monkeypatch.setattr("routes.manage_segments.resolve_effective_grants", lambda ctx, **_: [])
    mock_ctx.return_value = _ctx(principal_type=principal_type)

    status, _ = _post(FILE_ASSET, "", _write_body((1,), **extra))

    assert status == 403
    assert lanes.list_lanes(T, FILE_ASSET) == []


@patch("routes.manage_segments.get_current_context")
def test_service_with_verified_run_writes_without_caller_grant(mock_ctx, plane, monkeypatch):
    """The pipeline's own signed call for a verified run keeps pipeline authority."""
    monkeypatch.setattr("routes.manage_segments.resolve_effective_grants", lambda ctx, **_: [])
    mock_ctx.return_value = _ctx(principal_type="service", principal_id="asset-svc")
    body = _write_body(
        (1,), producedBy={"runId": "run-42"}, declaredWriteTargets=["audio.transcript"]
    )

    status, _ = _post(FILE_ASSET, "", body)

    assert status == 201


@patch("routes.manage_segments.get_current_context")
def test_rollback_is_gone(mock_ctx, plane):
    mock_ctx.return_value = _ctx()
    status, _ = _post(FILE_ASSET, "/rollback", {"namespace": "audio.transcript", "version": 1})
    assert status == 404


# ---------------------------------------------------------------------------
# Enforcement order
# ---------------------------------------------------------------------------


@patch("routes.manage_segments.get_current_context")
def test_missing_asset_404(mock_ctx, plane):
    mock_ctx.return_value = _ctx()
    assert _post("nope", "", _write_body())[0] == 404
    assert _get("nope", namespace="audio.transcript")[0] == 404


@patch("routes.manage_segments.get_current_context")
def test_unknown_namespace_is_refused_422_and_wrong_grain_422(mock_ctx, plane):
    lanes, resolver = plane
    mock_ctx.return_value = _ctx()
    status, out = _post(FILE_ASSET, "", _write_body(namespace="no.such"))
    assert status == 422 and out["error"]["code"] == "METADATA_NAMESPACE_NOT_GOVERNED"
    assert lanes.list_lanes(T, FILE_ASSET) == []
    resolver.segment_ns("whole.ns", grain="whole")
    status, out = _post(FILE_ASSET, "", _write_body(namespace="whole.ns"))
    assert status == 422 and out["error"]["code"] == "SEGMENT_GRAIN_MISMATCH"


@patch("routes.manage_segments.get_current_context")
def test_a_block_with_no_usable_major_is_refused_422_and_nothing_is_stored(mock_ctx, plane):
    from shared_utilities.namespace_governance import NamespaceNoUsableMajor

    lanes, resolver = plane
    resolver.refuse("draft.only", NamespaceNoUsableMajor("draft.only"))
    mock_ctx.return_value = _ctx()
    status, out = _post(FILE_ASSET, "", _write_body(namespace="draft.only"))
    assert status == 422 and out["error"]["code"] == "METADATA_NAMESPACE_NO_USABLE_MAJOR"
    assert lanes.list_lanes(T, FILE_ASSET) == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("", None),
        (
            "/edit",
            {
                "namespace": "technical.video",
                "segmentId": "s1",
                "startMs": 0,
                "baseDigest": "d",
                "changes": {"label": "x"},
            },
        ),
        ("/commit", {"namespace": "technical.video", "version": 1}),
        ("/promote", {"namespace": "technical.video", "version": 1}),
        ("/reject", {"namespace": "technical.video", "version": 1}),
        ("/revert", {"namespace": "technical.video", "version": 1}),
        ("/restore", {"namespace": "technical.video", "toVersion": 1}),
    ],
)
@patch("routes.manage_segments.get_current_context")
def test_a_per_file_namespace_is_refused_422_wrong_scope_and_nothing_is_stored(
    mock_ctx, plane, path, body
):
    """A segment write to a `representation` namespace is refused on every path that takes one."""
    lanes, resolver = plane
    resolver.segment_ns("technical.video", scope="representation")
    mock_ctx.return_value = _ctx()
    status, out = _post(FILE_ASSET, path, body or _write_body(namespace="technical.video"))
    assert status == 422 and out["error"]["code"] == "METADATA_NAMESPACE_WRONG_SCOPE", out
    assert lanes.list_lanes(T, FILE_ASSET) == []


@pytest.mark.parametrize(
    ("path", "body_extra"),
    [("", {}), ("/commit", {"version": 1})],
)
@patch("routes.manage_segments.get_current_context")
def test_an_unavailable_schema_service_is_a_503_and_nothing_is_stored(
    mock_ctx, plane, path, body_extra
):
    """The old degraded branch stored a candidate with validation skipped."""
    from shared_utilities.schema_client import SchemaUnavailableError

    lanes, resolver = plane
    resolver.refuse("audio.transcript", SchemaUnavailableError("down"))
    mock_ctx.return_value = _ctx()
    body = _write_body() if not path else {"namespace": "audio.transcript", **body_extra}
    status, out = _post(FILE_ASSET, path, body)
    assert status == 503 and out["error"]["code"] == "SCHEMA_UNAVAILABLE"
    assert lanes.list_lanes(T, FILE_ASSET) == []


@patch("routes.manage_segments.get_current_context")
def test_a_segment_edit_while_the_schema_service_is_down_is_a_503(mock_ctx, plane):
    from shared_utilities.schema_client import SchemaUnavailableError

    lanes, resolver = plane
    resolver.refuse("audio.transcript", SchemaUnavailableError("down"))
    mock_ctx.return_value = _ctx()
    status, out = _edit(FILE_ASSET, {"id": "x", "startMs": 0, "digest": "d"})
    assert status == 503 and out["error"]["code"] == "SCHEMA_UNAVAILABLE"
    assert lanes.list_lanes(T, FILE_ASSET) == []


@pytest.mark.parametrize("path", ["/promote", "/reject"])
@patch("routes.manage_segments.get_current_context")
def test_promote_and_reject_while_the_schema_service_is_down_are_503_and_move_nothing(
    mock_ctx, plane, path
):
    from shared_utilities.schema_client import SchemaUnavailableError

    lanes, resolver = plane
    mock_ctx.return_value = _ctx()
    status, out = _post(
        FILE_ASSET, "", _write_body(namespace="audio.transcript", destination="candidate")
    )
    assert status == 201
    version = out["data"]["version"]
    before = lanes.get_state(T, FILE_ASSET, "audio.transcript")
    resolver.refuse("audio.transcript", SchemaUnavailableError("down"))

    status, out = _post(FILE_ASSET, path, {"namespace": "audio.transcript", "version": version})

    assert status == 503 and out["error"]["code"] == "SCHEMA_UNAVAILABLE"
    assert lanes.get_state(T, FILE_ASSET, "audio.transcript") == before
    assert lanes.get_version(T, FILE_ASSET, "audio.transcript", version)["outcome"] == "pending"


@patch("routes.manage_segments.get_current_context")
def test_promote_of_a_namespace_with_no_block_is_404_and_with_no_major_422(mock_ctx, plane):
    from shared_utilities.namespace_governance import NamespaceNoUsableMajor

    _, resolver = plane
    mock_ctx.return_value = _ctx()
    status, _ = _post(FILE_ASSET, "/promote", {"namespace": "no.block", "version": 1})
    assert status == 404
    resolver.refuse("draft.only", NamespaceNoUsableMajor("draft.only"))
    status, _ = _post(FILE_ASSET, "/promote", {"namespace": "draft.only", "version": 1})
    assert status == 422


@patch("routes.manage_segments.get_current_context")
def test_a_crowded_chunk_is_written_and_one_oversized_segment_is_refused(
    mock_ctx, plane, published
):
    """Rows that together pass one item's limit are stored whole; only a single segment
    larger than an item is refused, and the refusal says to make the segment smaller."""
    mock_ctx.return_value = _ctx()
    crowded = [
        {"timeRange": _tr(s), "payload": {"label": f"{s} " + "w" * 4000}} for s in range(120)
    ]
    status, body = _post(FILE_ASSET, "", {"namespace": "audio.transcript", "items": crowded})
    assert status == 201, body
    status, body = _get(FILE_ASSET, namespace="audio.transcript", limit=200)
    assert status == 200 and len(body["data"]["segments"]["items"]) == 120

    huge = [{"timeRange": _tr(0), "payload": {"label": "x" * 400_000}}]
    status, out = _post(FILE_ASSET, "", {"namespace": "audio.transcript", "items": huge})
    assert status == 422 and out["error"]["code"] == "SEGMENT_CHUNK_TOO_LARGE", out
    message = json.dumps(out)
    assert "make the segment smaller" in message and "chunking" not in message


@patch("routes.manage_segments.get_current_context")
def test_item_cap_400_names_the_limit(mock_ctx, plane, monkeypatch):
    mock_ctx.return_value = _ctx()
    monkeypatch.setattr("routes.manage_segments.MAX_ITEMS", 2)
    status, out = _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    assert status == 400 and "2-item cap" in json.dumps(out)


@patch("routes.manage_segments.get_current_context")
def test_four_eyes_holds_the_write_and_refuses_the_authors_own_promote(mock_ctx, plane):
    _, resolver = plane
    resolver.segment_ns("audio.transcript", require_distinct_promoter=True)
    mock_ctx.return_value = _ctx()
    status, out = _post(FILE_ASSET, "", _write_body((0,)))
    assert status == 201 and out["data"]["alias"] == "candidate"
    p = out["data"]["version"]
    status, out = _post(FILE_ASSET, "/promote", {"namespace": "audio.transcript", "version": p})
    assert status == 403
    mock_ctx.return_value = _ctx(principal_id="u2", user_id="u2")
    status, out = _post(FILE_ASSET, "/promote", {"namespace": "audio.transcript", "version": p})
    assert status == 200, out


@patch("routes.manage_segments.get_current_context")
def test_an_unverified_run_is_forced_to_a_pending_version(mock_ctx, plane, monkeypatch):
    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.manage_segments._execution_verifier", FakeVerifier(verified=True, eligible=False)
    )
    status, out = _post(FILE_ASSET, "", {**_write_body((0,)), "producedBy": {"runId": "run-9"}})
    assert status == 201 and out["data"]["alias"] == "candidate"


# ---------------------------------------------------------------------------
# Erasure
# ---------------------------------------------------------------------------


@patch("routes.manage_segments.get_current_context")
def test_redaction_clears_the_field_in_production_history_and_pending_rows(
    mock_ctx, plane, published
):
    mock_ctx.return_value = _ctx()
    items = [
        {"timeRange": _tr(0), "payload": {"label": "a", "personId": "person-1"}},
        {"timeRange": _tr(1), "payload": {"label": "b", "personId": "person-2"}},
    ]
    _post(FILE_ASSET, "", {"namespace": "audio.transcript", "items": items})  # v1
    items2 = [{"timeRange": _tr(0), "payload": {"label": "a2", "personId": "person-1"}}]
    _post(FILE_ASSET, "", {"namespace": "audio.transcript", "items": items2})  # v2 (H# of v1)
    _post(
        FILE_ASSET,
        "",
        {"namespace": "audio.transcript", "items": items, "destination": "candidate"},
    )  # pending
    published.clear()
    status, out = _post(
        FILE_ASSET,
        "/redact",
        {
            "namespace": "audio.transcript",
            "field": "personId",
            "value": "person-1",
            "erasureId": "er-1",
        },
    )
    assert status == 200, out
    assert out["data"]["itemsRedacted"] == 3 and out["data"]["rowsRedacted"] == 3
    for version in (1, 2):
        _, read = _get(FILE_ASSET, namespace="audio.transcript", version=version)
        assert all(
            "personId" not in i["payload"] or i["payload"]["personId"] != "person-1"
            for i in read["data"]["segments"]["items"]
        )
    _, v1 = _get(FILE_ASSET, namespace="audio.transcript", version=1)
    assert [i["payload"].get("personId") for i in v1["data"]["segments"]["items"]] == [
        None,
        "person-2",
    ]
    _, pending = _get(FILE_ASSET, namespace="audio.transcript", alias="candidate")
    assert "personId" not in pending["data"]["segments"]["items"][0]["payload"]
    detail = _event_detail(published[0])
    assert "person-1" not in json.dumps(detail)
    assert detail["erasure_id"] == "er-1" and detail["rows_redacted"] == 3


@patch("routes.manage_segments.get_current_context")
def test_only_allowlisted_fields_are_redactable(mock_ctx, plane):
    mock_ctx.return_value = _ctx()
    status, out = _post(
        FILE_ASSET,
        "/redact",
        {"namespace": "audio.transcript", "field": "label", "value": "x", "erasureId": "er-1"},
    )
    assert status == 400 and "not redactable" in json.dumps(out)


@patch("routes.manage_segments.get_current_context")
def test_restore_without_a_range_rolls_a_whole_lane_back_but_not_a_live_one(mock_ctx, plane):
    """What the version panel's "roll back" does now: a whole-lane restore to a version,
    allowed on a title, refused on a range-only lane."""
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1, 2)))  # v1
    _post(FILE_ASSET, "", _write_body((0, 5)))  # v2
    status, out = _post(FILE_ASSET, "/restore", {"namespace": "audio.transcript", "toVersion": 1})
    assert status == 200, out
    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    assert [i["startMs"] for i in read["data"]["segments"]["items"]] == [0, 1000, 2000]

    _post(LIVE_ASSET, "", _window(0))
    status, _ = _post(LIVE_ASSET, "/restore", {"namespace": "audio.transcript", "toVersion": 1})
    assert status == 400


@patch("routes.manage_segments.get_current_context")
def test_an_overview_reads_hour_summaries_not_rows(mock_ctx, plane):
    """A zoomed-out view reads the lane's SUM#H items over the range."""
    mock_ctx.return_value = _ctx()
    for k in range(3):
        _post(LIVE_ASSET, "", _window(k))
    status, out = _get(
        LIVE_ASSET, namespace="audio.transcript", summary="hour", fromMs=0, toMs=3 * 60_000
    )
    assert status == 200, out
    summary = out["data"]["summary"]
    assert summary["level"] == "hour" and len(summary["items"]) == 1
    assert "segments" not in out["data"]
    # relative API times, one entry per chunk with its span and row count
    hour = summary["items"][0]
    assert hour["rows"] == 12 and [e["rows"] for e in hour["entries"]] == [4, 4, 4]
    assert [(e["fromMs"], e["toMs"]) for e in hour["entries"]] == [
        (0, 60_000),
        (60_000, 120_000),
        (120_000, 180_000),
    ]
    assert hour["entries"][0]["firstMs"] == 0 and hour["entries"][0]["lastEndMs"] <= 60_000
    assert hour["fromMs"] <= 0 < hour["toMs"] <= 3_600_000
    status, out = _get(LIVE_ASSET, namespace="audio.transcript", summary="week", fromMs=0, toMs=1)
    assert status == 400


# ---------------------------------------------------------------------------
# Segments (main), on lanes: version= reads, from_version on alias moves.
# max_duration_ms has no lane equivalent to test: a lane records max_span_ms itself.
# ---------------------------------------------------------------------------


@patch("routes.manage_segments.get_current_context")
def test_get_segments_at_a_pinned_version(mock_ctx, plane, published):
    """``version=`` reads one lane at a pinned version — what a replay needs."""
    mock_ctx.return_value = _ctx()
    assert _post(FILE_ASSET, "", _write_body((0, 1)))[0] == 201
    assert _post(FILE_ASSET, "", _write_body((0, 1, 2)))[0] == 201

    status, body = _get(FILE_ASSET, namespace="audio.transcript", version=1)
    assert status == 200, body
    seg = body["data"]["segments"]
    assert seg["version"] == 1
    assert seg["alias"] == "version"
    assert len(seg["items"]) == 2

    # Unknown version is a 404, not an empty page.
    status, _ = _get(FILE_ASSET, namespace="audio.transcript", version=9)
    assert status == 404

    # version without namespace, both alias and version, non-integer, < 1: all 400.
    for params in (
        {"version": "1"},
        {"namespace": "audio.transcript", "version": "1", "alias": "production"},
        {"namespace": "audio.transcript", "version": "one"},
        {"namespace": "audio.transcript", "version": "0"},
    ):
        status, _ = _get(FILE_ASSET, **params)
        assert status == 400, params


@patch("routes.manage_segments.get_current_context")
def test_alias_moves_carry_from_version(mock_ctx, plane, published):
    """The contract REQUIRES ``from_version``; a lane's production is per chunk, so the
    emitter spells it as an explicit null rather than dropping the key."""
    mock_ctx.return_value = _ctx()
    _post(FILE_ASSET, "", _write_body((0, 1)))
    status, held = _post(FILE_ASSET, "", _write_body((0, 7), destination="candidate"))
    assert status == 201
    published.clear()
    status, _ = _post(
        FILE_ASSET,
        "/promote",
        {"namespace": "audio.transcript", "version": held["data"]["version"]},
    )
    assert status == 200
    moves = [e for e in published if getattr(e, "detail_type", "") == "MetadataAliasUpdated"]
    assert moves
    for move in moves:
        detail = _event_detail(move)
        assert "from_version" in detail and detail["from_version"] is None


# ---------------------------------------------------------------------------
# Reframe crop lanes: a saved plan must render
# ---------------------------------------------------------------------------


def _crop_item(start, duration, x):
    return {
        "timeRange": _tr(start, duration),
        "payload": {
            "cropX": x,
            "cropY": 0,
            "cropWidth": 608,
            "cropHeight": 1080,
            "sourceWidth": 1920,
            "sourceHeight": 1080,
            "cropSource": "manual",
        },
    }


@patch("routes.manage_segments.get_current_context")
def test_a_crop_plan_with_a_gap_is_refused_and_nothing_is_written(mock_ctx, plane, published):
    lanes, resolver = plane
    resolver.segment_ns("reframe.crop.9x16")
    mock_ctx.return_value = _ctx()
    body = {
        "namespace": "reframe.crop.9x16",
        "items": [_crop_item(0, 2, 0), _crop_item(3, 2, 656)],
        "destination": "candidate",
    }
    status, resp = _post(FILE_ASSET, "", body)
    assert status == 422
    assert [e["rule"] for e in resp["error"]["validationErrors"]] == ["crop_span_gap"]
    assert lanes.get_state(T, FILE_ASSET, "reframe.crop.9x16") is None and published == []


@patch("routes.manage_segments.get_current_context")
def test_a_contiguous_crop_plan_saves(mock_ctx, plane, published):
    _, resolver = plane
    resolver.segment_ns("reframe.crop.9x16")
    mock_ctx.return_value = _ctx()
    body = {
        "namespace": "reframe.crop.9x16",
        "items": [_crop_item(0, 2, 0), _crop_item(2, 2, 656)],
        "destination": "candidate",
    }
    status, resp = _post(FILE_ASSET, "", body)
    assert status == 201, resp
    assert resp["data"]["segmentCount"] == 2


# ---------------------------------------------------------------------------
# Review hold (plan): a lane in review moves only on the review's approval.
# Main built it on the version-keyed alias row; here the hold lives on the lane's
# ``STATE`` and a review pins a PENDING version, which is what promote names.
# ---------------------------------------------------------------------------

NS = "audio.transcript"


class FakeReviews:
    def __init__(self):
        self.reviews = {}
        self.configured = True

    def add(self, review_id, status, versions, asset_id=FILE_ASSET):
        from domain.review_hold import ReviewPin

        self.reviews[review_id] = ReviewPin(review_id, status, (asset_id,), versions)

    def get(self, tenant_id, review_id):
        return self.reviews.get(review_id)


@pytest.fixture
def reviews(monkeypatch):
    fake = FakeReviews()
    monkeypatch.setattr("routes.manage_segments._review_reader", fake)
    return fake


def _seed_pending(count=2):
    """A production version, then ``count`` pending versions over disjoint ranges (so
    each promotes on its own). Answers the pending numbers, oldest first."""
    status, _ = _post(FILE_ASSET, "", _write_body((0, 1)))
    assert status == 201
    out = []
    for k in range(count):
        start = 10 * (k + 1)
        status, held = _post(
            FILE_ASSET,
            "",
            _write_body(
                (start, start + 1),
                destination="candidate",
                replaceRange={"startSeconds": start, "endSeconds": start + 10},
            ),
        )
        assert status == 201 and held["data"]["alias"] == "candidate", held
        out.append(held["data"]["version"])
    return out


def _promote_pending(version):
    return _post(FILE_ASSET, "/promote", {"namespace": NS, "version": version})


def _hold(review_id):
    return _post(FILE_ASSET, "/review-hold", {"namespace": NS, "reviewId": review_id})


def _lane_hold(lanes):
    return lanes.get_state(T, FILE_ASSET, NS).review_hold


@patch("routes.manage_segments.get_current_context")
def test_a_hold_takes_its_version_from_the_review(mock_ctx, plane, published, reviews):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p2})
    status, body = _hold("r1")
    assert status == 201, body
    assert body["data"]["version"] == p2
    assert _lane_hold(lanes)["review_id"] == "r1"


@patch("routes.manage_segments.get_current_context")
def test_a_hold_on_a_version_the_lane_does_not_have_is_404(mock_ctx, plane, published, reviews):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _seed_pending()
    reviews.add("r1", "pending", {NS: 99})
    status, _ = _hold("r1")
    assert status == 404
    assert _lane_hold(lanes) is None


@pytest.mark.parametrize(
    ("review", "reason"),
    [
        (None, "does not exist"),
        (("pending", {"other.lane": 1}, FILE_ASSET), "pins no version"),
        (("pending", {NS: 2}, LIVE_ASSET), "not about asset"),
        (("approved", {NS: 2}, FILE_ASSET), "already approved"),
    ],
)
@patch("routes.manage_segments.get_current_context")
def test_a_hold_needs_an_open_review_of_this_lane(
    mock_ctx, plane, published, reviews, review, reason
):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _seed_pending()
    if review:
        reviews.add("r1", review[0], review[1], asset_id=review[2])
    status, body = _hold("r1")
    assert status == 422
    assert reason in body["error"]["validationErrors"][0]["message"]
    assert _lane_hold(lanes) is None


@patch("routes.manage_segments.get_current_context")
def test_promote_is_refused_while_the_review_is_open(mock_ctx, plane, published, reviews):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    reviews.add("r1", "in_progress", {NS: p2})
    assert _hold("r1")[0] == 201
    status, body = _promote_pending(p2)
    assert status == 409 and body["error"]["code"] == "REVIEW_REQUIRED"
    assert body["error"]["details"]["reviewVersion"] == p2
    assert lanes.get_version(T, FILE_ASSET, NS, p2)["outcome"] == "pending"


@patch("routes.manage_segments.get_current_context")
def test_an_approval_promotes_only_the_reviewed_version(mock_ctx, plane, published, reviews):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    p1, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p1})
    _hold("r1")
    reviews.add("r1", "approved", {NS: p1})
    status, body = _promote_pending(p2)
    assert status == 409 and f"approved version {p1}" in body["error"]["message"]
    status, out = _promote_pending(p1)
    assert status == 200, out
    assert out["data"]["applied"][0]["pendingVersion"] == p1
    assert _lane_hold(lanes) is None
    # The hold is gone, so the next promote is an ordinary edit again.
    assert _promote_pending(p2)[0] == 200


@patch("routes.manage_segments.get_current_context")
def test_a_rejected_review_keeps_the_hold(mock_ctx, plane, published, reviews):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p2})
    _hold("r1")
    reviews.add("r1", "rejected", {NS: p2})
    status, body = _promote_pending(p2)
    assert status == 409 and body["error"]["code"] == "REVIEW_REJECTED"
    assert _lane_hold(lanes)["review_id"] == "r1"


@pytest.mark.parametrize("status_after", ["cancelled", "timed_out", None])
@patch("routes.manage_segments.get_current_context")
def test_a_review_that_ended_undecided_releases_the_hold(
    mock_ctx, plane, published, reviews, status_after
):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    p1, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p2})
    _hold("r1")
    if status_after is None:
        reviews.reviews.clear()
    else:
        reviews.add("r1", status_after, {NS: p2})
    assert _promote_pending(p1)[0] == 200
    assert _lane_hold(lanes) is None


@pytest.mark.parametrize("status_after", ["cancelled", "timed_out", None])
@patch("routes.manage_segments.get_current_context")
def test_a_write_after_the_review_ended_undecided_publishes(
    mock_ctx, plane, published, reviews, status_after
):
    """A save on a lane whose review ended undecided is current again, and clears the hold."""
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p2})
    assert _hold("r1")[0] == 201
    if status_after is None:
        reviews.reviews.clear()
    else:
        reviews.add("r1", status_after, {NS: p2})
    status, body = _post(
        FILE_ASSET,
        "",
        _write_body((40, 41), replaceRange={"startSeconds": 40, "endSeconds": 50}),
    )
    assert status == 201, body
    assert body["data"]["alias"] == "production"
    assert body["data"]["gateReason"] != "held_for_review"
    assert _lane_hold(lanes) is None


@pytest.mark.parametrize(
    ("status_after", "shown"),
    [("timed_out", False), ("cancelled", False), ("rejected", True), ("approved", True)],
)
@patch("routes.manage_segments.get_current_context")
def test_the_lane_read_hides_a_hold_whose_review_ended_undecided(
    mock_ctx, plane, published, reviews, status_after, shown
):
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p2})
    assert _hold("r1")[0] == 201
    reviews.add("r1", status_after, {NS: p2})
    status, body = _get(FILE_ASSET, namespace=NS, alias="candidate")
    assert status == 200, body
    expected = {"reviewId": "r1", "version": p2, "status": status_after} if shown else None
    assert body["data"]["segments"]["reviewHold"] == expected
    assert body["data"]["groups"][0]["reviewHold"] == expected
    # A read never writes: the hold is cleared by the next write or promote.
    assert _lane_hold(lanes)["review_id"] == "r1"


@patch("routes.manage_segments.get_current_context")
def test_lanes_without_a_hold_promote_as_before(mock_ctx, plane, published, reviews):
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    assert _promote_pending(p2)[0] == 200


@patch("routes.manage_segments.get_current_context")
def test_a_direct_write_to_a_held_lane_lands_candidate(mock_ctx, plane, published, reviews):
    """A lane held for review moves only on approval: a write with ``destination: auto``
    cannot publish around the reviewer, so it is held as a pending version."""
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p2})
    assert _hold("r1")[0] == 201
    pending = lanes.get_state(T, FILE_ASSET, NS).pending_count

    status, body = _post(
        FILE_ASSET,
        "",
        _write_body((40, 41), replaceRange={"startSeconds": 40, "endSeconds": 50}),
    )
    assert status == 201, body
    assert body["data"]["alias"] == "candidate"
    assert body["data"]["gateReason"] == "held_for_review"
    assert lanes.get_state(T, FILE_ASSET, NS).pending_count == pending + 1


@patch("routes.manage_segments.get_current_context")
def test_revert_and_restore_are_refused_while_an_open_review_holds_the_lane(
    mock_ctx, plane, published, reviews
):
    """Main gated rollback like promote; revert and restore are what replaced it."""
    lanes, _ = plane
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    production = lanes.get_state(T, FILE_ASSET, NS).latest
    reviews.add("r1", "pending", {NS: p2})
    _hold("r1")
    status, body = _post(FILE_ASSET, "/revert", {"namespace": NS, "version": 1})
    assert status == 409 and body["error"]["code"] == "REVIEW_REQUIRED", body
    status, body = _post(FILE_ASSET, "/restore", {"namespace": NS, "toVersion": 1})
    assert status == 409 and body["error"]["code"] == "REVIEW_REQUIRED", body
    assert lanes.get_state(T, FILE_ASSET, NS).latest == production
    # Once the review is cancelled the hold no longer applies, and the revert releases it.
    reviews.add("r1", "cancelled", {NS: p2})
    status, body = _post(FILE_ASSET, "/revert", {"namespace": NS, "version": 1})
    assert status == 200, body
    assert _lane_hold(lanes) is None


@patch("routes.manage_segments.get_current_context")
def test_the_lane_read_names_its_review_hold(mock_ctx, plane, published, reviews):
    mock_ctx.return_value = _ctx()
    _, p2 = _seed_pending()
    reviews.add("r1", "pending", {NS: p2})
    _hold("r1")
    status, body = _get(FILE_ASSET, namespace=NS, alias="candidate")
    assert status == 200, body
    hold = {"reviewId": "r1", "version": p2, "status": "pending"}
    assert body["data"]["segments"]["reviewHold"] == hold
    [group] = body["data"]["groups"]
    assert group["reviewHold"] == hold


@patch("routes.manage_segments.get_current_context")
def test_each_segment_version_records_the_block_version_it_was_checked_against(
    mock_ctx, plane, monkeypatch
):
    lanes, _ = plane
    monkeypatch.setattr("routes.manage_segments._validator", FakeValidator(version="1.3.0"))
    mock_ctx.return_value = _ctx()

    status, body = _post(FILE_ASSET, "", _write_body((0, 1, 2)))
    assert status == 201, body
    assert lanes.get_version(T, FILE_ASSET, "audio.transcript", 1)["block_version"] == "1.3.0"

    _, read = _get(FILE_ASSET, namespace="audio.transcript")
    monkeypatch.setattr("routes.manage_segments._validator", FakeValidator(version="1.4.0"))
    status, out = _edit(FILE_ASSET, read["data"]["segments"]["items"][1])
    assert status == 201, out
    assert lanes.get_version(T, FILE_ASSET, "audio.transcript", 2)["block_version"] == "1.4.0"
