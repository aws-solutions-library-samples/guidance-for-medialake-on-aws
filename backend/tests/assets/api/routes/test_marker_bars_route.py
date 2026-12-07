"""GET /assets/{id}/marker-bars — the route around the projection.

The projection itself is covered exhaustively in ``tests/assets/test_marker_bars.py``.
What matters here is the wiring: tenant scoping, the 404 probe, the envelope, and
above all that a FAILING display-overlay read still returns a usable lane list.
That last one is the whole reason the overlay is a separate resolver — a cosmetic
read must never be able to fail a data read.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


class FakeRepo:
    def __init__(self, aliases=None):
        self.aliases = aliases if aliases is not None else []
        self.seen_tenants: list[str] = []

    def find_meta_core(self, tenant_id, asset_id):
        return {"asset_id": asset_id} if asset_id == "a1" else None

    # The lane directory (``LANE#`` rows) is what the route reads now — one small row per
    # lane, never a lane's rows. ``production``/``candidate`` of the alias fixture map to
    # ``latest``+``production_count`` and a pending version.
    def list_lane_states(self, tenant_id, asset_id):
        self.seen_tenants.append(tenant_id)
        return [
            {
                "namespace": a["namespace"],
                "latest": a.get("latest") or a.get("production") or 0,
                "production_count": a.get("production_count", 0),
                "pending_count": 1 if a.get("candidate") is not None else 0,
                "chunk_ms": 60_000,
                "head_ms": 0,
            }
            for a in self.aliases
        ]

    def list_pending(self, tenant_id, asset_id, namespace, *, limit=50, cursor=None):
        for a in self.aliases:
            if a["namespace"] == namespace and a.get("candidate") is not None:
                return [{"version": a["candidate"]}], None
        return [], None


class FakeCatalog:
    def __init__(self, records=None, raises=False):
        self._records = records or {}
        self._raises = raises
        self.calls = 0

    def resolve(self):
        self.calls += 1
        if self._raises:
            raise RuntimeError("schema service unavailable")
        return self._records


def _ctx():
    ctx = MagicMock()
    ctx.tenant_id = "t1"
    ctx.user_id = "u1"
    ctx.principal_type = "user"
    ctx.principal_id = "u1"
    ctx.correlation_id = "req-1"
    return ctx


def _event(asset_id="a1"):
    return {
        "httpMethod": "GET",
        "path": f"/assets/{asset_id}/marker-bars",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"asset_id": asset_id},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _resolve(event):
    from api.handler import handler

    lambda_ctx = MagicMock()
    lambda_ctx.function_name = "test-function"
    lambda_ctx.memory_limit_in_mb = 128
    lambda_ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    lambda_ctx.aws_request_id = "test-request-id"
    result = handler(event, lambda_ctx)
    return result.get("statusCode", 200), json.loads(result.get("body") or "{}")


def _alias(namespace="audio.transcript", **over):
    row = {
        "namespace": namespace,
        "production": 4,
        "candidate": None,
        "latest": 4,
        "production_count": 12,
        "candidate_count": 0,
    }
    row.update(over)
    return row


@pytest.fixture
def wired(monkeypatch):
    """Wire the route to fakes; returns a setter for (aliases, catalog)."""

    def _wire(aliases=None, catalog=None):
        repo = FakeRepo(aliases)
        cat = catalog or FakeCatalog()
        monkeypatch.setattr("routes.manage_segments._repository", repo)
        monkeypatch.setattr("routes.manage_segments._lanes", repo)
        monkeypatch.setattr("routes.manage_segments._namespace_catalog", cat)
        return repo, cat

    return _wire


@patch("routes.manage_segments.get_current_context")
def test_returns_the_bar_list(mock_ctx, wired):
    wired([_alias()])
    mock_ctx.return_value = _ctx()
    status, body = _resolve(_event())
    assert status == 200
    bars = body["data"]["bars"]
    assert len(bars) == 1
    assert bars[0]["namespace"] == "audio.transcript"
    assert bars[0]["alias"] == "production"
    assert bars[0]["defaultVisible"] is True


@patch("routes.manage_segments.get_current_context")
def test_unknown_asset_is_404(mock_ctx, wired):
    wired([_alias()])
    mock_ctx.return_value = _ctx()
    status, _ = _resolve(_event(asset_id="nope"))
    assert status == 404


@patch("routes.manage_segments.get_current_context")
def test_an_asset_with_no_segments_returns_an_empty_list_not_404(mock_ctx, wired):
    # "No time-bound metadata yet" is the normal state for most assets, not an
    # error. A 404 here would make every plain asset look broken.
    wired([])
    mock_ctx.return_value = _ctx()
    status, body = _resolve(_event())
    assert status == 200
    assert body["data"]["bars"] == []


@patch("routes.manage_segments.get_current_context")
def test_reads_scoped_to_the_ambient_tenant(mock_ctx, wired):
    repo, _ = wired([_alias()])
    mock_ctx.return_value = _ctx()
    _resolve(_event())
    assert repo.seen_tenants == ["t1"]


@patch("routes.manage_segments.get_current_context")
def test_a_failing_overlay_read_still_returns_lanes(mock_ctx, wired):
    # The reason the overlay is its own resolver, and why the route guards it too:
    # a cosmetic Schema Service read must never be able to fail a segment data
    # read. The resolver degrades its own HTTP failures, so this fake raises from
    # `resolve()` itself to simulate a BUG in the resolver — the lane list must
    # still render, with a derived label, group and colour token.
    wired([_alias()], catalog=FakeCatalog(raises=True))
    mock_ctx.return_value = _ctx()
    status, body = _resolve(_event())
    assert status == 200
    bar = body["data"]["bars"][0]
    assert bar["namespace"] == "audio.transcript"
    assert bar["label"] == "Transcript"
    assert bar["group"] == "audio"
    assert bar["colorToken"] == "speech"


@patch("routes.manage_segments.get_current_context")
def test_overlay_supplies_label_group_and_order(mock_ctx, wired):
    wired(
        [_alias()],
        catalog=FakeCatalog(
            {
                "audio.transcript": {
                    "displayName": "Transcript",
                    "group": "Audio",
                    "groupOrder": 2,
                    "order": 1,
                }
            }
        ),
    )
    mock_ctx.return_value = _ctx()
    _, body = _resolve(_event())
    bar = body["data"]["bars"][0]
    assert bar["label"] == "Transcript"
    assert bar["group"] == "Audio"
    assert bar["order"] == 1


@patch("routes.manage_segments.get_current_context")
def test_missing_overlay_falls_back_to_derived_values(mock_ctx, wired):
    wired([_alias()], catalog=FakeCatalog({}))
    mock_ctx.return_value = _ctx()
    _, body = _resolve(_event())
    bar = body["data"]["bars"][0]
    assert bar["label"] == "Transcript"  # humanized from the namespace
    assert bar["group"] == "audio"  # dotted prefix
    assert bar["colorToken"] == "speech"  # hierarchy walk


@patch("routes.manage_segments.get_current_context")
def test_levels_inner_keys_survive_camel_casing(mock_ctx, wired):
    # `levels.field` and `values[].value` name SCHEMA fields. The envelope
    # camelCases recursively by default, which would rename the very field the
    # client matches payload values against — hence `preserve_keys`.
    levels = {
        "field": "sentiment",
        "display": "split",
        "values": [{"value": "very_positive", "label": "Very positive", "order": 1}],
    }
    wired([_alias()], catalog=FakeCatalog({"audio.transcript": {"levels": levels}}))
    mock_ctx.return_value = _ctx()
    _, body = _resolve(_event())
    got = body["data"]["bars"][0]["levels"]
    assert got["field"] == "sentiment"
    assert got["values"][0]["value"] == "very_positive"


@patch("routes.manage_segments.get_current_context")
def test_emits_both_aliases_with_candidate_hidden(mock_ctx, wired):
    wired([_alias(production=4, candidate=5, candidate_count=13)])
    mock_ctx.return_value = _ctx()
    _, body = _resolve(_event())
    bars = body["data"]["bars"]
    assert [(b["alias"], b["defaultVisible"]) for b in bars] == [
        ("production", True),
        ("candidate", False),
    ]


@patch("routes.manage_segments.get_current_context")
def test_the_overlay_is_read_once_per_request(mock_ctx, wired):
    # Per REQUEST, not per lane: a per-lane read would turn one asset with 12
    # lanes into 12 cross-service calls.
    _, cat = wired([_alias(namespace="audio.transcript"), _alias(namespace="appearances.faces")])
    mock_ctx.return_value = _ctx()
    _resolve(_event())
    assert cat.calls == 1
