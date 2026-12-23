"""set-share-link 1.0.0: the guards, reuse, the retry key, replays and revoke."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from handler import link_key  # noqa: E402
from medialake_node_core.assets import ShareLinkCreation  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import ServiceRefusedError  # noqa: E402
from medialake_node_core.tenant_settings import PipelineGuards, PipelineLimits  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
#: Row paths an output with no link rows (revoke, dry-run create, nothing found) lacks.
_NO_LINK_ROWS = tuple(
    f"links[].{k}" for k in ("link_id", "asset_id", "expires_at", "allow_download", "reused")
)

NOW = 1_800_000_000
HOUR = 3600


def _link(link_id, asset_id="a-1", *, pipeline_id="p-1", hours_left=100.0, active=True, **kw):
    return {
        "linkId": link_id,
        "assetId": asset_id,
        "subject": {"kind": "asset", "assetId": asset_id},
        "expiresAt": None if hours_left is None else int(NOW + hours_left * HOUR),
        "allowDownload": False,
        "active": active,
        "pipelineId": pipeline_id,
        **kw,
    }


class _Assets:
    """Fake accessor: share links per asset, with call records."""

    def __init__(self, links=None, *, replay=None, create_error=None, list_error=None):
        self.links: dict[str, list[dict[str, Any]]] = links or {}
        self.replay = replay  # a link returned with 200 (created=False)
        self.create_error = create_error
        self.list_error = list_error
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def list_share_links(self, asset_id):
        self.calls.append(("list", asset_id, {}))
        if self.list_error:
            raise self.list_error
        return [dict(link) for link in self.links.get(asset_id, []) if link.get("active")]

    def create_share_link(self, asset_id, **kwargs):
        self.calls.append(("create", asset_id, kwargs))
        if self.create_error:
            raise self.create_error
        if self.replay is not None:
            return ShareLinkCreation(link=dict(self.replay), created=False)
        link = _link(f"new-{asset_id}", asset_id, hours_left=kwargs["expires_in_hours"])
        link["allowDownload"] = kwargs["allow_download"]
        return ShareLinkCreation(link=link, created=True)

    def revoke_share_link(self, asset_id, link_id):
        self.calls.append(("revoke", asset_id, {"link_id": link_id}))
        rows = self.links.get(asset_id, [])
        for row in rows:
            if row["linkId"] == link_id:
                row["active"] = False
                return True
        return False

    def writes(self):
        return [c for c in self.calls if c[0] != "list"]


def _ctx(assets, *, execution_id="exec-1", chunk_index=None, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id=execution_id,
        instance_id="n_link",
        correlation_id="c1",
        node_id="set-share-link",
        version="1.0.0",
        node_run_id=f"nr-{execution_id}",
        config=config,
        logger=logging.getLogger("test-set-share-link"),
        data_bucket="data",
        execution_prefix=f"executions/t1/p-1/{execution_id}/",
    )
    ctx.assets = assets
    ctx.chunk_index = chunk_index
    return ctx


def _guards(enabled=True, hours=168):
    return PipelineGuards(
        share_links_enabled=enabled,
        max_share_link_hours=hours,
        max_generations_per_run=5,
        max_vision_items_per_step=100,
    )


def _run(ctx, data=None, *, enabled=True, hours=168, limit=50, now=NOW):
    with (
        patch.object(h, "read_pipeline_guards", return_value=_guards(enabled, hours)) as g,
        patch.object(h, "read_pipeline_limits", return_value=PipelineLimits(limit, 50)),
        patch.object(h, "_now", return_value=now),
    ):
        out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    g.assert_called_once_with(ctx.http, ctx.tenant_id)
    return out


def _create(assets, data=None, **config):
    config = {"action": "create", "expires_in_hours": 48, **config}
    return _run(_ctx(assets, **config), data, **_pop_run(config))


def _pop_run(config):
    return {k: config.pop(k) for k in ("enabled", "hours", "limit", "now") if k in config}


# ---------------------------------------------------------------------------
# Guards: switch, expiry cap, item cap. All fail before any asset call.
# ---------------------------------------------------------------------------


def test_switch_off_fails_create_before_any_call():
    assets = _Assets()
    with pytest.raises(NodePermanentError, match="SHARE_LINKS_DISABLED"):
        _run(_ctx(assets, action="create", expires_in_hours=1, items=["a-1"]), enabled=False)
    assert assets.calls == []


def test_switch_off_fails_a_dry_run_create_too():
    assets = _Assets()
    with pytest.raises(NodePermanentError, match="SHARE_LINKS_DISABLED"):
        _run(
            _ctx(assets, action="create", expires_in_hours=1, items=["a-1"], dry_run=True),
            enabled=False,
        )
    assert assets.calls == []


def test_switch_off_still_lets_revoke_run():
    assets = _Assets({"a-1": [_link("l-1")]})
    out = _run(_ctx(assets, action="revoke", items=["a-1"]), enabled=False)
    assert out.data["changed_count"] == 1
    assert ("revoke", "a-1", {"link_id": "l-1"}) in assets.calls


def test_expiry_over_the_tenant_cap_fails_before_any_call():
    assets = _Assets()
    with pytest.raises(NodePermanentError, match="SHARE_LINK_HOURS_OVER_CAP"):
        _create(assets, items=["a-1"], expires_in_hours=169)
    assert assets.calls == []


def test_expiry_at_a_lowered_cap_passes_and_over_it_fails():
    _create(_Assets(), items=["a-1"], expires_in_hours=5, hours=5)
    with pytest.raises(NodePermanentError, match="SHARE_LINK_HOURS_OVER_CAP"):
        _create(_Assets(), items=["a-1"], expires_in_hours=6, hours=5)


@pytest.mark.parametrize("value", [None, "", 0, -1, 1.5, True, "abc"])
def test_create_needs_a_whole_positive_expiry(value):
    assets = _Assets()
    with pytest.raises(NodePermanentError, match="expires_in_hours"):
        _create(assets, items=["a-1"], expires_in_hours=value)
    assert assets.calls == []


@pytest.mark.parametrize("window", [10, 11])
def test_reuse_window_at_or_above_the_expiry_fails(window):
    with pytest.raises(NodePermanentError, match="reuse_if_hours_left"):
        _create(_Assets(), items=["a-1"], expires_in_hours=10, reuse_if_hours_left=window)


def test_unknown_action_fails():
    with pytest.raises(NodePermanentError, match="action"):
        _run(_ctx(_Assets(), action="purge", items=["a-1"]))


def test_over_the_item_cap_fails_with_no_asset_call():
    assets = _Assets()
    with pytest.raises(NodePermanentError, match="over the limit of 2"):
        _create(assets, items=["a-1", "a-2", "a-3"], limit=2)
    assert assets.calls == []


def test_max_items_only_lowers_the_cap():
    assets = _Assets()
    with pytest.raises(NodePermanentError, match="over the limit of 1"):
        _create(assets, items=["a-1", "a-2"], max_items=1)
    assert assets.calls == []


def test_password_setting_is_refused():
    with pytest.raises(NodePermanentError, match="password"):
        _create(_Assets(), items=["a-1"], password="x")


def test_empty_items_fails_by_default_and_succeeds_when_allowed():
    with pytest.raises(NodePermanentError, match="Nothing to share"):
        _create(_Assets(), items=[])
    out = _create(_Assets(), items=[], fail_when_empty=False)
    assert out.data["links"] == [] and out.data["items"] == []
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result", absent_ok=_NO_LINK_ROWS)


# ---------------------------------------------------------------------------
# Create: new link, retry key, pipelineId
# ---------------------------------------------------------------------------


def test_new_link_sends_key_pipeline_id_and_no_download():
    assets = _Assets()
    out = _create(assets, items=["a-1"])
    (call,) = assets.writes()
    assert call[0] == "create" and call[1] == "a-1"
    assert call[2] == {
        "expires_in_hours": 48,
        "idempotency_key": link_key("exec-1", "n_link", "a-1"),
        "pipeline_id": "p-1",
        "allow_download": False,
        "subject": None,
    }
    assert out.data["links"] == [
        {
            "link_id": "new-a-1",
            "asset_id": "a-1",
            "expires_at": NOW + 48 * HOUR,
            "allow_download": False,
            "reused": False,
        }
    ]
    assert out.data["changed"][0]["code"] == "CREATED"
    assert out.data["items"] == [{"asset_id": "a-1"}]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")


def test_allow_download_is_sent_when_turned_on():
    assets = _Assets()
    _create(assets, items=["a-1"], allow_download=True)
    assert assets.writes()[0][2]["allow_download"] is True


def test_key_is_stable_across_attempts_and_differs_per_iteration_and_asset():
    first, second = _Assets(), _Assets()
    _create(first, items=["a-1", "a-2"])
    retried = _ctx(second, action="create", expires_in_hours=48, items=["a-1", "a-2"])
    retried.retry_attempt = 1
    retried.node_run_id = "nr-other"
    _run(retried)
    keys = [c[2]["idempotency_key"] for c in first.writes()]
    assert keys == [c[2]["idempotency_key"] for c in second.writes()]
    assert len(set(keys)) == 2
    assert link_key("exec-1", "n_link", "a-1", "0") != link_key("exec-1", "n_link", "a-1", "1")
    assert len(link_key("e" * 300, "n" * 300, "a" * 300)) <= 128


def test_map_iteration_goes_into_the_key():
    assets = _Assets()
    ctx = _ctx(assets, chunk_index=3, action="create", expires_in_hours=48, items=["a-1"])
    _run(ctx)
    assert assets.writes()[0][2]["idempotency_key"] == link_key("exec-1", "n_link", "a-1", "3")


def test_segment_is_sent_as_the_subject():
    assets = _Assets()
    _create(assets, items=["a-1"], segment={"start": 1, "end": 2})
    subject = assets.writes()[0][2]["subject"]
    assert subject["kind"] == "asset_segment" and subject["assetId"] == "a-1"


def test_segment_ref_on_another_asset_fails_before_any_call():
    assets = _Assets()
    ref = {
        "kind": "asset_segment",
        "assetId": "a-9",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 0, "rate": 1},
                "duration": {"value": 1, "rate": 1},
            },
        },
    }
    with pytest.raises(NodePermanentError, match="a-9"):
        _create(assets, items=["a-1"], segment={"ref": ref})
    assert assets.calls == []


# ---------------------------------------------------------------------------
# Reuse (Q38)
# ---------------------------------------------------------------------------


def test_reuses_this_pipelines_live_link_with_enough_time_left():
    assets = _Assets({"a-1": [_link("own", hours_left=30)]})
    out = _create(assets, items=["a-1"])
    assert assets.writes() == []
    assert out.data["links"] == [
        {
            "link_id": "own",
            "asset_id": "a-1",
            "expires_at": NOW + 30 * HOUR,
            "allow_download": False,
            "reused": True,
        }
    ]
    assert out.data["unchanged"][0]["code"] == "REUSED"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")


def test_another_pipelines_or_a_persons_link_is_not_reused():
    assets = _Assets(
        {"a-1": [_link("other", pipeline_id="p-2"), _link("person", pipeline_id=None)]}
    )
    out = _create(assets, items=["a-1"])
    assert [c[0] for c in assets.writes()] == ["create"]
    assert out.data["links"][0]["reused"] is False


def test_an_expired_link_listed_active_is_not_reused():
    assets = _Assets({"a-1": [_link("stale", hours_left=-1)]})
    out = _create(assets, items=["a-1"])
    assert [c[0] for c in assets.writes()] == ["create"]
    assert out.data["links"][0]["link_id"] == "new-a-1"


def test_a_link_with_too_little_time_left_is_not_reused():
    assets = _Assets({"a-1": [_link("short", hours_left=23)]})
    _create(assets, items=["a-1"])
    assert [c[0] for c in assets.writes()] == ["create"]


def test_reuse_window_can_be_lowered():
    assets = _Assets({"a-1": [_link("short", hours_left=0.75)]})
    out = _create(assets, items=["a-1"], expires_in_hours=1, reuse_if_hours_left=0.5)
    assert assets.writes() == []
    assert out.data["links"][0]["reused"] is True


def test_default_reuse_window_is_half_the_expiry_below_48_hours():
    # expires_in_hours 10: the default window is 5 h. 6 h left is reused, 4 h left is not.
    assets = _Assets({"a-1": [_link("own", hours_left=6)]})
    out = _create(assets, items=["a-1"], expires_in_hours=10)
    assert out.data["links"][0]["reused"] is True
    assets = _Assets({"a-1": [_link("own", hours_left=4)]})
    out = _create(assets, items=["a-1"], expires_in_hours=10)
    assert out.data["links"][0]["reused"] is False


class _StoringAssets(_Assets):
    """A fake whose create stores the link with its expiry from the call time."""

    def __init__(self):
        super().__init__()
        self.at = NOW

    def create_share_link(self, asset_id, **kwargs):
        made = super().create_share_link(asset_id, **kwargs)
        link = {**made.link, "linkId": f"l-{len(self.writes())}"}
        link["expiresAt"] = self.at + kwargs["expires_in_hours"] * HOUR
        self.links.setdefault(asset_id, []).append(link)
        return ShareLinkCreation(link=link, created=True)


def test_a_24_hour_link_is_reused_by_the_next_run_a_minute_later():
    assets = _StoringAssets()
    first = _create(assets, items=["a-1"], expires_in_hours=24)
    assert first.data["changed"][0]["code"] == "CREATED"
    assets.at = NOW + 60
    second = _run(
        _ctx(assets, execution_id="exec-2", action="create", items=["a-1"], expires_in_hours=24),
        now=NOW + 60,
    )
    assert second.data["unchanged"][0]["code"] == "REUSED"
    assert second.data["links"][0]["link_id"] == first.data["links"][0]["link_id"]
    assert [c[0] for c in assets.writes()] == ["create"]


def test_a_link_with_more_time_left_than_the_current_cap_is_not_reused():
    # The cap was lowered to 24 h after this link was made with 150 h.
    assets = _Assets({"a-1": [_link("long", hours_left=150)]})
    out = _create(assets, items=["a-1"], expires_in_hours=24, hours=24)
    assert [c[0] for c in assets.writes()] == ["create"]
    assert out.data["links"][0]["reused"] is False


def test_a_link_with_no_expiry_or_other_download_or_subject_is_not_reused():
    assets = _Assets(
        {
            "a-1": [
                _link("forever", hours_left=None),
                _link("dl", allowDownload=True),
                _link("seg", subject={"kind": "asset_segment", "assetId": "a-1"}),
            ]
        }
    )
    _create(assets, items=["a-1"])
    assert [c[0] for c in assets.writes()] == ["create"]


def test_reuse_picks_the_link_with_most_time_left():
    assets = _Assets({"a-1": [_link("x", hours_left=30), _link("y", hours_left=90)]})
    out = _create(assets, items=["a-1"])
    assert out.data["links"][0]["link_id"] == "y"


# ---------------------------------------------------------------------------
# 200 replay (S5)
# ---------------------------------------------------------------------------


def test_a_live_200_replay_is_reported_reused():
    assets = _Assets(replay=_link("first", hours_left=47))
    out = _create(assets, items=["a-1"])
    assert out.data["links"][0] == {
        "link_id": "first",
        "asset_id": "a-1",
        "expires_at": NOW + 47 * HOUR,
        "allow_download": False,
        "reused": True,
    }
    assert out.data["unchanged"][0]["code"] == "REUSED"


def test_a_revoked_200_replay_is_refused_not_reused():
    assets = _Assets(replay=_link("first", active=False))
    out = _create(assets, items=["a-1"])
    assert out.data["links"] == []
    assert out.data["refused"] == [
        {
            "asset_id": "a-1",
            "link_id": "first",
            "code": "REPLAYED_LINK_INACTIVE",
            "reason": "the retry key returned a link that was revoked",
        }
    ]


def test_an_expired_200_replay_is_refused_not_reused():
    assets = _Assets(replay=_link("first", hours_left=-2))
    out = _create(assets, items=["a-1"])
    assert out.data["links"] == []
    assert out.data["refused"][0]["code"] == "REPLAYED_LINK_EXPIRED"


def test_fail_on_refused_fails_after_every_asset_was_tried():
    assets = _Assets(replay=_link("first", active=False))
    with pytest.raises(NodePermanentError, match="REPLAYED_LINK_INACTIVE"):
        _create(assets, items=["a-1", "a-2"], fail_on_refused=True)
    assert [c[1] for c in assets.writes()] == ["a-1", "a-2"]


def test_a_route_refusal_is_refused_per_asset():
    err = ServiceRefusedError("Cannot create share link", status_code=400, code="BAD_REQUEST")
    out = _create(_Assets(create_error=err), items=["a-1"])
    assert out.data["refused"][0]["code"] == "BAD_REQUEST"
    assert out.data["refused"][0]["asset_id"] == "a-1"


def test_a_missing_asset_on_list_is_refused():
    err = ServiceRefusedError("Asset a-1 not found", status_code=404, code="NOT_FOUND")
    assets = _Assets(list_error=err)
    out = _create(assets, items=["a-1"])
    assert out.data["refused"][0]["code"] == "NOT_FOUND"
    assert assets.writes() == []


# ---------------------------------------------------------------------------
# Revoke
# ---------------------------------------------------------------------------


def test_revoke_by_id_revokes_that_link():
    assets = _Assets({"a-1": [_link("l-1"), _link("l-2")]})
    out = _run(_ctx(assets, action="revoke", items=["a-1"], link_id="l-2"))
    assert assets.writes() == [("revoke", "a-1", {"link_id": "l-2"})]
    assert out.data["changed"] == [
        {"asset_id": "a-1", "link_id": "l-2", "code": "REVOKED", "reason": "revoked"}
    ]


@pytest.mark.parametrize("owner", ["p-2", None])
def test_revoke_by_id_of_another_pipelines_or_a_persons_link_is_refused(owner):
    assets = _Assets({"a-1": [_link("theirs", pipeline_id=owner)]})
    out = _run(_ctx(assets, action="revoke", items=["a-1"], link_id="theirs"))
    assert assets.writes() == []
    assert out.data["refused"] == [
        {
            "asset_id": "a-1",
            "link_id": "theirs",
            "code": "NOT_OWN_LINK",
            "reason": "the link was not made by this pipeline",
        }
    ]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result", absent_ok=_NO_LINK_ROWS)
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result", absent_ok=_NO_LINK_ROWS)


def test_revoke_without_id_revokes_only_this_pipelines_links():
    assets = _Assets({"a-1": [_link("own"), _link("theirs", pipeline_id="p-2"), _link("own2")]})
    out = _run(_ctx(assets, action="revoke", items=["a-1"]))
    assert assets.writes() == [
        ("revoke", "a-1", {"link_id": "own"}),
        ("revoke", "a-1", {"link_id": "own2"}),
    ]
    assert out.data["changed_count"] == 2


def test_revoke_of_a_gone_link_is_unchanged_with_no_call():
    assets = _Assets({"a-1": [_link("l-1", active=False)]})
    out = _run(_ctx(assets, action="revoke", items=["a-1"], link_id="l-1"))
    assert assets.writes() == []
    assert out.data["unchanged"] == [
        {
            "asset_id": "a-1",
            "link_id": "l-1",
            "code": "UNCHANGED",
            "reason": "already revoked or gone",
        }
    ]


def test_revoke_that_meets_a_404_is_unchanged():
    assets = _Assets({"a-1": [_link("l-1")]})
    assets.revoke_share_link = lambda asset_id, link_id: False  # gone between list and delete
    out = _run(_ctx(assets, action="revoke", items=["a-1"], link_id="l-1"))
    assert out.data["unchanged"][0]["code"] == "UNCHANGED"


def test_revoke_with_no_own_link_reports_the_asset_unchanged():
    assets = _Assets({"a-1": [_link("theirs", pipeline_id="p-2")]})
    out = _run(_ctx(assets, action="revoke", items=["a-1"]))
    assert assets.writes() == []
    assert out.data["unchanged"][0]["code"] == "UNCHANGED"
    assert out.data["unchanged"][0]["asset_id"] == "a-1"


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------


def test_dry_run_create_writes_nothing_and_reports_what_would_happen():
    assets = _Assets({"a-2": [_link("own", "a-2")]})
    out = _create(assets, items=["a-1", "a-2"], dry_run=True)
    assert assets.writes() == []
    assert out.data["dry_run"] is True
    assert out.data["changed"] == [
        {"asset_id": "a-1", "code": "WOULD_CREATE", "reason": "no reusable link"}
    ]
    assert out.data["unchanged"][0]["code"] == "REUSED"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="result")


def test_dry_run_revoke_writes_nothing():
    assets = _Assets({"a-1": [_link("l-1")]})
    out = _run(_ctx(assets, action="revoke", items=["a-1"], dry_run=True))
    assert assets.writes() == []
    assert out.data["changed"][0]["code"] == "WOULD_REVOKE"
    assert assets.links["a-1"][0]["active"] is True


def test_dry_run_text_flag_is_read_strictly():
    with pytest.raises(NodePermanentError, match="dry_run"):
        _create(_Assets(), items=["a-1"], dry_run="yes")
