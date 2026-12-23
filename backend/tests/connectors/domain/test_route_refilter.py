"""``routes_need_refilter``: a prefix-only update re-filters the connector routes."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3] / "src" / "connectors"
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from domain.route_refilter import routes_need_refilter  # noqa: E402


def test_a_prefix_only_change_refilters():
    """Regression: PATCH {"prefix": "e2e/"} left the subscribers on the old pattern."""
    assert routes_need_refilter({"prefix": "e2e/"})


def test_clearing_the_prefix_refilters():
    assert routes_need_refilter({"prefix": ""})


def test_a_prefix_filter_change_still_refilters():
    assert routes_need_refilter({"prefix_filter": {"mode": "whitelist", "patterns": []}})


def test_unrelated_updates_do_not_touch_the_routes():
    assert not routes_need_refilter({"description": "x", "processing_config": {}})
    assert not routes_need_refilter({})


# ---------------------------------------------------------------------------
# Pattern version and reconcile planning
# ---------------------------------------------------------------------------

import json  # noqa: E402

from domain.route_refilter import (  # noqa: E402
    ROUTE_PATTERN_VERSION,
    STALE_FIELD,
    VERSION_FIELD,
    build_s3_event_pattern,
    plan_route_reconcile,
    route_location,
)


def _connector(**over):
    return {
        "tenant_id": "t-1",
        "connector_id": "c-1",
        "config": {"bucketName": "b", "prefix": "media/"},
        "event_bridge_subscriber_arns": "arn:sub/1,arn:sub/2",
        **over,
    }


def test_the_pattern_admits_annotation_events_and_scopes_the_prefix():
    pattern = json.loads(build_s3_event_pattern("b", "media/"))
    assert "Object Annotation Created" in pattern["detail-type"]
    assert pattern["detail"] == {
        "bucket": {"name": ["b"]},
        "object": {"key": [{"prefix": "media/"}]},
    }


def test_a_record_without_a_version_is_stale():
    refilter, stale = plan_route_reconcile(
        [_connector()], main_account="111", main_region="us-east-1"
    )
    assert [r["location"] for r in refilter] == ["v2"]
    assert refilter[0]["subscriber_arns"] == ["arn:sub/1", "arn:sub/2"]
    assert json.loads(refilter[0]["pattern"]) == json.loads(build_s3_event_pattern("b", "media/"))
    assert stale == []


def test_a_current_record_is_left_alone():
    refilter, stale = plan_route_reconcile(
        [_connector(**{VERSION_FIELD: ROUTE_PATTERN_VERSION})], main_account="111", main_region="r"
    )
    assert (refilter, stale) == ([], [])


def test_a_classic_rule_is_refiltered_in_its_own_region():
    c = _connector(
        event_bridge_subscriber_arns="",
        event_bridge_rule_name="rule-1",
        deployment_region="eu-west-1",
    )
    (item,), _ = plan_route_reconcile([c], main_account="111", main_region="us-east-1")
    assert (item["location"], item["rule_name"], item["region"]) == (
        "classic",
        "rule-1",
        "eu-west-1",
    )


def test_a_cross_account_route_with_a_rule_is_refiltered_remotely():
    c = _connector(
        connector_id="x",
        event_bridge_subscriber_arns="",
        event_bridge_rule_name="rule-x",
        deployment_account_id="222",
        deployment_region="ap-south-1",
    )
    (item,), stale = plan_route_reconcile([c], main_account="111", main_region="us-east-1")
    assert stale == []
    assert item["location"] == "remote"
    assert item["rule_name"] == "rule-x" and item["region"] == "ap-south-1"
    assert item["credentials"] == {
        "source": "satellite_directory",
        "tenant_id": "t-1",
        "account_id": "222",
    }


def test_a_satellite_route_uses_the_satellite_account_and_region():
    c = _connector(
        event_bridge_subscriber_arns="",
        event_bridge_rule_name="r",
        satellite_account_id="333",
        satellite_region="ap-south-1",
    )
    (item,), _ = plan_route_reconcile([c], main_account="111", main_region="us-east-1")
    assert (item["location"], item["region"]) == ("remote", "ap-south-1")
    assert item["credentials"]["account_id"] == "333"


def test_primary_account_routes_carry_no_credentials():
    (item,), _ = plan_route_reconcile([_connector()], main_account="111", main_region="r")
    assert item["credentials"] is None


def test_routes_that_cannot_be_reached_are_marked_stale_not_refiltered():
    no_rule = _connector(connector_id="x", deployment_account_id="222")
    no_account = _connector(connector_id="s", satellite_region="ap-south-1")
    marked = _connector(connector_id="m", deployment_account_id="222", **{STALE_FIELD: True})
    refilter, stale = plan_route_reconcile(
        [no_rule, no_account, marked], main_account="111", main_region="r"
    )
    assert refilter == []
    assert [c["connector_id"] for c in stale] == ["x", "s"]


def test_remote_routes_already_denied_go_last_in_the_budget():
    def remote(cid, **over):
        return _connector(
            connector_id=cid,
            event_bridge_subscriber_arns="",
            event_bridge_rule_name="r",
            deployment_account_id="222",
            **over,
        )

    denied = [remote(f"d-{i}", **{STALE_FIELD: True}) for i in range(3)]
    fresh = remote("fresh")
    refilter, _ = plan_route_reconcile(
        [*denied, fresh], main_account="111", main_region="r", budget=2
    )
    assert [r["connector"]["connector_id"] for r in refilter] == ["fresh", "d-0"]


def test_the_budget_caps_one_run():
    many = [_connector(connector_id=f"c-{i}") for i in range(30)]
    refilter, _ = plan_route_reconcile(many, main_account="111", main_region="r", budget=5)
    assert len(refilter) == 5


def test_a_connector_without_a_route_is_skipped():
    assert route_location(_connector(event_bridge_subscriber_arns=""), main_account="111") == "none"


# A connector with its own landing bucket (found live, 2026-12-20: the reconcile rebuilt a
# landing connector's filter with an empty bucket name and its copies never became assets).

LANDING = "ml2-dev-connector-bd9f6f43-xc899bc3"


def _landing_connector(**over):
    """A landing connector's record: its settings name a bucket in another cloud."""
    return _connector(
        config={"projectId": "p", "sourceBucket": "customer-bucket"},
        landing_bucket_name=LANDING,
        **over,
    )


def test_a_landing_connectors_route_is_on_its_landing_bucket():
    from domain.route_refilter import route_bucket_name

    assert route_bucket_name(_landing_connector()) == LANDING
    assert route_bucket_name(_connector()) == "b"
    assert route_bucket_name({"bucket_name": "legacy"}) == "legacy"
    assert route_bucket_name({"config": {}}) == ""


def test_a_stale_landing_route_is_refiltered_on_the_landing_bucket():
    refilter, _ = plan_route_reconcile(
        [_landing_connector()], main_account="111", main_region="us-east-1"
    )

    (entry,) = refilter
    assert json.loads(entry["pattern"])["detail"] == {"bucket": {"name": [LANDING]}}


def test_a_route_whose_bucket_is_unknown_is_never_rebuilt():
    """A filter with no bucket matches nothing: leaving the route alone is the safe answer."""
    nameless = _connector(config={"sourceBucket": "customer-bucket"})

    refilter, stale = plan_route_reconcile([nameless], main_account="111", main_region="r")

    assert (refilter, stale) == ([], [])


def test_a_pattern_is_never_built_without_a_bucket():
    import pytest

    with pytest.raises(ValueError, match="bucket"):
        build_s3_event_pattern("")
