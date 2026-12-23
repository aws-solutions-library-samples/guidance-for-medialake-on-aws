"""set-entity-state 1.0.0: the guards, each action, each mapped answer, and a second run.

The fake below answers the entity routes the node calls: ``batch-get`` for the read, then
archive, trash (``DELETE``) and restore. Every write is logged so a test can say "nothing
was written".
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core import service_urls  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceDeniedError,
    ServiceFailedError,
)
from medialake_node_core.tenant_settings import PipelineLimits  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
)

_MANIFEST_PATH = Path(__file__).resolve().parents[1] / "node-manifest.json"
_MANIFEST = load_manifest(_MANIFEST_PATH)
BASE = "https://api.example.com/v1"
ENT = f"{BASE}/entities"


class _Response:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


def _error(status: int, code: str, message: str = "refused") -> _Response:
    return _Response(status, {"error": {"code": code, "message": message}})


class _Http:
    """Entities as the node sees them. ``entities``: id -> summary fields."""

    def __init__(self, entities: dict[str, dict[str, Any]] | None = None) -> None:
        self.entities = entities or {}
        self.answers: dict[tuple[str, str], _Response] = {}  # (verb, id) -> forced answer
        self.calls: list[tuple[str, str, Any]] = []

    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if not c[1].endswith("/batch-get")]

    def post(self, url: str, json: Any = None, **_: Any) -> _Response:
        self.calls.append(("POST", url, json))
        if url == f"{ENT}/batch-get":
            results = []
            for i in json["entityIds"]:
                e = self.entities.get(i)
                results.append(
                    {"entityId": i, "result": "found", **e}
                    if e is not None and "result" not in e
                    else {"entityId": i, "result": (e or {}).get("result", "not_found")}
                )
            return _Response(200, {"data": {"results": results}})
        entity_id, _, verb = url.removeprefix(f"{ENT}/").partition("/")
        forced = self.answers.get((verb, entity_id))
        if forced is not None:
            return forced
        e = self.entities[entity_id]
        if verb == "archive":
            e["lifecycleState"] = "archived"
        elif verb == "restore":
            e["status"], e["trashed"] = "active", False
        return _Response(200, {"data": {"entityId": entity_id}})

    def delete(self, url: str, **_: Any) -> _Response:
        self.calls.append(("DELETE", url, None))
        entity_id = url.removeprefix(f"{ENT}/")
        forced = self.answers.get(("trash", entity_id))
        if forced is not None:
            return forced
        self.entities[entity_id].update(status="deleted", trashed=True)
        return _Response(204)


def _active(**extra: Any) -> dict[str, Any]:
    return {"status": "active", "lifecycleState": "active", "trashed": False, **extra}


def _trashed() -> dict[str, Any]:
    return {"status": "deleted", "lifecycleState": "active", "trashed": True}


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _ctx(http, subjects=None, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_state",
        correlation_id="c1",
        node_id="set-entity-state",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-set-entity-state"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.http = http
    ctx.subject_inputs = list(subjects or [])
    return ctx


def _run(ctx, limit: int = 100):
    with patch.object(h, "read_pipeline_limits", return_value=PipelineLimits(limit, 50)):
        return h.handler.__wrapped__(ctx, NodeInput(data={}))


def _codes(out, bucket: str) -> dict[str, str]:
    return {e["entity_id"]: e["code"] for e in out.data[bucket]}


# --- action set --------------------------------------------------------------


def test_no_purge_action_exists():
    actions = {
        o["value"]
        for p in json.loads(_MANIFEST_PATH.read_text())["parameters"]
        if p["name"] == "action"
        for o in p["options"]
    }
    assert actions == {"archive", "trash", "restore"} == set(h.ACTIONS)
    http = _Http({"e1": _trashed()})
    with pytest.raises(NodePermanentError, match="not an action"):
        _run(_ctx(http, entity_ids=["e1"], action="purge"))
    assert http.calls == []


# --- archive -------------------------------------------------------------------


def test_archive_sends_the_run_as_evidence():
    http = _Http({"e1": _active()})
    out = _run(_ctx(http, entity_ids=["e1"], action="archive", reason="retracted"))
    assert _codes(out, "changed") == {"e1": "CHANGED"}
    assert http.writes() == [
        (
            "POST",
            f"{ENT}/e1/archive",
            {
                "authorization": {"policyRef": h.POLICY_REF, "runId": "nr-1"},
                "reason": "retracted",
            },
        )
    ]
    assert out.data["entity_ids"] == ["e1"]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")


def test_unattended_gate_is_refused_per_entity_and_the_others_still_run():
    http = _Http({"e1": _active(), "e2": _active(), "e3": _active()})
    http.answers[("archive", "e2")] = _error(403, "UNATTENDED_IDENTITIES_OFF", "gated")
    out = _run(_ctx(http, entity_ids=["e1", "e2", "e3"], action="archive"))
    assert _codes(out, "refused") == {"e2": "UNATTENDED_IDENTITIES_OFF"}
    assert _codes(out, "changed") == {"e1": "CHANGED", "e3": "CHANGED"}
    assert [c[1] for c in http.writes()] == [f"{ENT}/{i}/archive" for i in ("e1", "e2", "e3")]


def test_a_plain_403_fails_the_step():
    http = _Http({"e1": _active(), "e2": _active()})
    http.answers[("archive", "e1")] = _error(403, "FORBIDDEN")
    with pytest.raises(ServiceDeniedError):
        _run(_ctx(http, entity_ids=["e1", "e2"], action="archive"))
    assert len(http.writes()) == 1


def test_not_an_identity_is_refused():
    http = _Http({"e1": _active()})
    http.answers[("archive", "e1")] = _error(400, "ENT_NOT_AN_IDENTITY")
    out = _run(_ctx(http, entity_ids=["e1"], action="archive"))
    assert _codes(out, "refused") == {"e1": "NOT_AN_IDENTITY"}


def test_a_merged_entity_is_refused_without_a_call():
    http = _Http({"e1": _active(lifecycleState="merged", mergedInto="e9")})
    out = _run(_ctx(http, entity_ids=["e1"], action="archive"))
    assert _codes(out, "refused") == {"e1": "MERGED"}
    assert http.writes() == []


def test_a_merged_422_from_the_route_is_refused_merged():
    http = _Http({"e1": _active()})
    http.answers[("archive", "e1")] = _error(
        422, "HTTP_422", "Entity 'e1' is merged into 'e9' — archive the surviving identity"
    )
    out = _run(_ctx(http, entity_ids=["e1"], action="archive"))
    assert _codes(out, "refused") == {"e1": "MERGED"}


def test_an_archived_entity_is_unchanged_and_not_written():
    http = _Http({"e1": _active(lifecycleState="archived")})
    out = _run(_ctx(http, entity_ids=["e1"], action="archive"))
    assert _codes(out, "unchanged") == {"e1": "UNCHANGED"}
    assert http.writes() == []


# --- trash -------------------------------------------------------------------------


def test_trash_then_a_second_run_writes_nothing():
    http = _Http({"e1": _active(), "e2": _trashed()})
    first = _run(_ctx(http, entity_ids=["e1", "e2"], action="trash"))
    assert _codes(first, "changed") == {"e1": "CHANGED"}
    assert _codes(first, "unchanged") == {"e2": "UNCHANGED"}
    assert http.writes() == [("DELETE", f"{ENT}/e1", None)]
    http.calls.clear()
    second = _run(_ctx(http, entity_ids=["e1", "e2"], action="trash"))
    assert second.data["changed"] == [] and second.data["unchanged_count"] == 2
    assert http.writes() == []


# --- restore -------------------------------------------------------------------------


def test_restore_not_in_trash_is_unchanged():
    http = _Http({"e1": _active(), "e2": _trashed()})
    http.answers[("restore", "e2")] = _error(409, "NOT_IN_TRASH")
    out = _run(_ctx(http, entity_ids=["e1", "e2"], action="restore"))
    assert _codes(out, "unchanged") == {"e1": "NOT_IN_TRASH", "e2": "NOT_IN_TRASH"}
    assert [c[1] for c in http.writes()] == [f"{ENT}/e2/restore"]


@pytest.mark.parametrize("code", ["ENTITY_PURGING", "ENTITY_TYPE_UNAVAILABLE"])
def test_restore_purging_or_type_gone_is_refused(code):
    http = _Http({"e1": _trashed(), "e2": _trashed()})
    http.answers[("restore", "e1")] = _error(409, code)
    out = _run(_ctx(http, entity_ids=["e1", "e2"], action="restore"))
    assert _codes(out, "refused") == {"e1": code}
    assert _codes(out, "changed") == {"e2": "CHANGED"}


@pytest.mark.parametrize("status", [409, 503])
def test_conflict_retry_fails_the_step_retryable(status):
    http = _Http({"e1": _trashed()})
    http.answers[("restore", "e1")] = _error(status, "CONFLICT_RETRY")
    expected = NodeTransientError if status == 409 else ServiceFailedError
    with pytest.raises(expected) as info:
        _run(_ctx(http, entity_ids=["e1"], action="restore"))
    assert getattr(info.value, "retryable", False) is True


# --- guards ------------------------------------------------------------------------------


def test_over_the_cap_fails_before_any_call():
    http = _Http({f"e{i}": _active() for i in range(4)})
    with pytest.raises(NodePermanentError, match="over the limit of 3"):
        _run(_ctx(http, entity_ids=[f"e{i}" for i in range(4)], action="trash", max_items=3))
    assert http.calls == []


def test_max_items_cannot_raise_the_tenant_limit():
    http = _Http({f"e{i}": _active() for i in range(3)})
    with pytest.raises(NodePermanentError, match="over the limit of 2"):
        _run(_ctx(http, entity_ids=["e0", "e1", "e2"], action="trash", max_items=50), limit=2)


def test_dry_run_reads_only():
    http = _Http({"e1": _active(), "e2": _trashed()})
    out = _run(_ctx(http, entity_ids=["e1", "e2"], action="trash", dry_run=True))
    assert _codes(out, "changed") == {"e1": "WOULD_CHANGE"}
    assert _codes(out, "unchanged") == {"e2": "UNCHANGED"}
    assert out.data["dry_run"] is True and http.writes() == []


def test_missing_and_unreadable_entities_are_refused():
    http = _Http({"hidden": {"result": "no_access"}})
    out = _run(_ctx(http, entity_ids=["gone", "hidden"], action="trash"))
    assert _codes(out, "refused") == {"gone": "NOT_FOUND", "hidden": "NO_ACCESS"}


def test_fail_on_refused_fails_after_every_entity_was_tried():
    http = _Http({"e1": _active(lifecycleState="merged"), "e2": _active()})
    with pytest.raises(NodePermanentError, match=r"1 of 2 entities were refused \(MERGED\)"):
        _run(_ctx(http, entity_ids=["e1", "e2"], action="archive", fail_on_refused=True))
    assert [c[1] for c in http.writes()] == [f"{ENT}/e2/archive"]


def test_empty_pick_fails_unless_fail_when_empty_is_off():
    http = _Http()
    with pytest.raises(NodePermanentError, match="Nothing to act on"):
        _run(_ctx(http, entity_ids=[], action="trash"))
    out = _run(_ctx(http, entity_ids=[], action="trash", fail_when_empty=False))
    assert out.data["changed_count"] == 0 and http.calls == []


def test_an_unset_pick_uses_the_runs_entity_subject():
    http = _Http({"s1": _active()})
    out = _run(_ctx(http, [{"kind": "entity", "entityId": "s1"}], action="trash"))
    assert _codes(out, "changed") == {"s1": "CHANGED"}


def test_a_given_empty_pick_never_falls_back_to_the_subject():
    http = _Http({"s1": _active()})
    out = _run(
        _ctx(
            http,
            [{"kind": "entity", "entityId": "s1"}],
            entity_ids="",
            action="trash",
            fail_when_empty=False,
        )
    )
    # Blank text counts as unset, so it falls back; an explicit empty list does not.
    assert _codes(out, "changed") == {"s1": "CHANGED"}
    http2 = _Http({"s1": _active()})
    out2 = _run(
        _ctx(
            http2,
            [{"kind": "entity", "entityId": "s1"}],
            entity_ids=[],
            action="trash",
            fail_when_empty=False,
        )
    )
    assert out2.data["changed"] == [] and http2.calls == []


def test_a_failed_limit_read_fails_before_any_call():
    http = _Http({"e1": _active()})
    err = ServiceFailedError("boom", status_code=503, code="HTTP_503")
    with (
        patch.object(h, "read_pipeline_limits", side_effect=err),
        pytest.raises(ServiceFailedError),
    ):
        h.handler.__wrapped__(_ctx(http, entity_ids=["e1"], action="trash"), NodeInput(data={}))
    assert http.calls == []
