"""The pure tiering decisions: selectors, warnings, retrieval plans, the read model."""

from __future__ import annotations

import pytest
from domain.storage_roots import Locator, StorageRoot
from domain.tiering_service import (
    DEFAULT_TIER_CLASSES,
    Direction,
    Outcome,
    TierMapping,
    decide_item,
    direction_of,
    plan_retrieval,
    representation_storage,
    resolve_target_class,
    select_representations,
    warnings_for,
)

from shared_utilities.exceptions import MediaLakeError

NOW = "2026-11-26T12:00:00Z"


def _root(**overrides) -> StorageRoot:
    fields = {
        "root_id": "conn-1",
        "tenant_id": "t1",
        "locator": Locator(provider="s3", bucket="b", region="us-east-1"),
        "config_rev": 1,
        "upload_permission": "read_write",
        "tiering": {"enabled": True},
    }
    fields.update(overrides)
    return StorageRoot(**fields)


def _loc(cls="STANDARD", status="available", **extra):
    return {
        "representation_id": "rep-1",
        "root_id": "conn-1",
        "key": "k.mxf",
        "storage_class": cls,
        "storage_status": status,
        **extra,
    }


class TestMapping:
    def test_defaults_when_the_connector_says_nothing(self):
        mapping = TierMapping.from_root(_root(tiering={}))
        assert not mapping.enabled
        assert mapping.classes == DEFAULT_TIER_CLASSES

    def test_the_connectors_choice_wins_per_tier(self):
        mapping = TierMapping.from_root(
            _root(tiering={"enabled": True, "classes": {"nearline": "standard_ia", "bogus": "X"}})
        )
        assert mapping.enabled
        assert mapping.class_for("nearline") == "STANDARD_IA"
        assert mapping.class_for("offline") == "DEEP_ARCHIVE"

    def test_resolve_target_class(self):
        mapping = TierMapping()
        assert (
            resolve_target_class(tier="offline", storage_class=None, mapping=mapping)
            == "DEEP_ARCHIVE"
        )
        assert (
            resolve_target_class(tier=None, storage_class="glacier", mapping=mapping) == "GLACIER"
        )
        for kwargs, code in (
            ({"tier": "offline", "storage_class": "GLACIER"}, "INVALID_TIER_REQUEST"),
            ({"tier": None, "storage_class": None}, "INVALID_TIER_REQUEST"),
            ({"tier": "cold", "storage_class": None}, "INVALID_STORAGE_TIER"),
            ({"tier": None, "storage_class": "REDUCED_REDUNDANCY"}, "INVALID_STORAGE_CLASS"),
        ):
            with pytest.raises(MediaLakeError) as info:
                resolve_target_class(mapping=mapping, **kwargs)
            assert (info.value.status_code, info.value.error_code) == (400, code)


class TestWarningsAndDirection:
    def test_direction(self):
        assert direction_of("STANDARD", "DEEP_ARCHIVE") is Direction.COLDER
        assert direction_of("DEEP_ARCHIVE", "GLACIER_IR") is Direction.WARMER
        assert direction_of("GLACIER", "STANDARD") is Direction.WARMER

    def test_minimum_duration_and_small_objects_warn_but_never_refuse(self):
        warnings = warnings_for(
            target_class="STANDARD_IA",
            locations=[_loc(), _loc()],
            components=[{"size_bytes": 10}, {"size_bytes": 10**7}],
        )
        codes = {w["code"]: w for w in warnings}
        assert codes["MINIMUM_STORAGE_DURATION"]["days"] == 30
        assert codes["SMALL_OBJECT"]["count"] == 1
        assert warnings_for(target_class="DEEP_ARCHIVE", locations=[_loc(size_bytes=10)]) == [
            {
                "code": "MINIMUM_STORAGE_DURATION",
                "message": "DEEP_ARCHIVE bills at least 180 days of storage, even if the object "
                "is moved or deleted sooner",
                "days": 180,
            }
        ]
        assert warnings_for(target_class="STANDARD", locations=[_loc(size_bytes=10)]) == []


class TestDecideItem:
    def _decide(self, locations, target="DEEP_ARCHIVE", root=None, **kw):
        return decide_item(
            asset_id="a",
            rep_id="rep-1",
            target_class=target,
            locations=locations,
            root=_root() if root is None else root,
            mapping=TierMapping.from_root(_root() if root is None else root),
            placement=kw.get("placement"),
            restore=kw.get("restore"),
            versions=kw.get("versions", []),
            current=kw.get("current", {"representation_id": "rep-1"}),
            now_iso=NOW,
        )

    def test_queued_names_the_object_the_command_addresses(self):
        d = self._decide([_loc(object_version_id="ov-1", size_bytes=5)])
        assert d.outcome is Outcome.QUEUED and d.direction is Direction.COLDER
        assert (d.root_id, d.key, d.object_version_id) == ("conn-1", "k.mxf", "ov-1")
        assert d.as_dict()["current_tier"] == "online" and d.as_dict()["target_tier"] == "offline"

    def test_already_in_class(self):
        assert self._decide([_loc("DEEP_ARCHIVE")]).outcome is Outcome.ALREADY_IN_CLASS

    def test_no_bytes(self):
        d = self._decide([_loc(status="deleted")])
        assert (d.outcome, d.reason) == (Outcome.REFUSED, "REPRESENTATION_UNAVAILABLE")

    @pytest.mark.parametrize(
        ("root", "target", "reason"),
        [
            (_root(upload_permission="read_only"), "DEEP_ARCHIVE", "CONNECTOR_READ_ONLY"),
            (_root(tiering={}), "DEEP_ARCHIVE", "TIERING_NOT_ENABLED"),
            (None, "DEEP_ARCHIVE", "ROOT_NOT_FOUND"),
        ],
    )
    def test_refusals(self, root, target, reason):
        d = decide_item(
            asset_id="a",
            rep_id="rep-1",
            target_class=target,
            locations=[_loc()],
            root=root,
            mapping=TierMapping.from_root(root),
            placement=None,
            restore=None,
            versions=[],
            current=None,
            now_iso=NOW,
        )
        assert (d.outcome, d.reason) == (Outcome.REFUSED, reason)

    def test_a_managed_root_is_refused(self):
        d = self._decide([_loc(root_id="managed:derived")])
        assert d.reason == "MANAGED_ROOT_NOT_TIERABLE"

    def test_warmer_needs_no_opt_in(self):
        d = self._decide([_loc("DEEP_ARCHIVE")], target="STANDARD", root=_root(tiering={}))
        assert d.outcome is Outcome.QUEUED and d.direction is Direction.WARMER

    def test_a_restore_in_flight_is_a_conflict(self):
        d = self._decide([_loc("GLACIER", "restore_initiated")], target="STANDARD")
        assert d.reason == "TIER_CHANGE_CONFLICT"

    def test_a_version_restore_in_flight_is_a_conflict(self):
        d = self._decide(
            [_loc()],
            restore={"status": "requested", "version_id": "v1", "requested_at": NOW},
        )
        assert d.reason == "TIER_CHANGE_CONFLICT"

    def test_a_different_placement_in_flight_is_a_conflict_the_same_is_not(self):
        other = {
            "request_id": "tp-9",
            "kind": "tier",
            "target_class": "GLACIER",
            "requested_at": NOW,
        }
        assert self._decide([_loc()], placement=other).reason == "TIER_CHANGE_CONFLICT"
        same = {**other, "target_class": "DEEP_ARCHIVE"}
        d = self._decide([_loc()], placement=same)
        assert d.outcome is Outcome.QUEUED and d.in_flight.request_id == "tp-9"


class TestSelection:
    def test_sources_by_default(self):
        reps = [
            {"representation_id": "src", "purposes": ["source/original"]},
            {"representation_id": "proxy", "purposes": ["proxy/viewing"]},
        ]
        assert [
            r["representation_id"] for r in select_representations(reps, include_derived=False)
        ] == ["src"]
        assert len(select_representations(reps, include_derived=True)) == 2


class TestRetrievalPlan:
    def test_offline_defaults(self):
        plan = plan_retrieval([_loc("DEEP_ARCHIVE")], retrieval_tier=None, days=None, now_iso=NOW)
        assert (plan.retrieval_tier.value, plan.days, plan.wait_minutes) == (
            "Standard",
            7,
            (60, 720),
        )
        assert not plan.already_readable

    def test_readable_is_a_no_op(self):
        plan = plan_retrieval([_loc("STANDARD")], retrieval_tier=None, days=None, now_iso=NOW)
        assert plan.already_readable
        restored = _loc("GLACIER", "restore_completed", restore_expiry="2999-01-01T00:00:00Z")
        assert plan_retrieval(
            [restored], retrieval_tier=None, days=None, now_iso=NOW
        ).already_readable

    def test_an_expired_restore_is_offline_again(self):
        gone = _loc("GLACIER", "restore_completed", restore_expiry="2000-01-01T00:00:00Z")
        assert not plan_retrieval(
            [gone], retrieval_tier=None, days=None, now_iso=NOW
        ).already_readable

    def test_intelligent_tiering_takes_no_days(self):
        it = _loc("INTELLIGENT_TIERING", access_tier="ARCHIVE_ACCESS")
        plan = plan_retrieval([it], retrieval_tier="Expedited", days=None, now_iso=NOW)
        assert plan.days is None and plan.wait_minutes == (1, 5)
        with pytest.raises(MediaLakeError) as info:
            plan_retrieval([it], retrieval_tier=None, days=3, now_iso=NOW)
        assert info.value.error_code == "INVALID_RETRIEVAL_DAYS"

    def test_no_locations(self):
        with pytest.raises(MediaLakeError) as info:
            plan_retrieval([], retrieval_tier=None, days=None, now_iso=NOW)
        assert info.value.status_code == 404


class TestReadModel:
    def test_representation_storage(self):
        rep = {"representation_id": "rep-1", "purposes": ["source/original"]}
        out = representation_storage(
            rep,
            locations=[_loc("GLACIER", "restore_initiated", location_id="l1", component_id="c1")],
            placement={
                "request_id": "tr-1",
                "kind": "retrieve",
                "requested_at": NOW,
                "status": "requested",
            },
            now_iso=NOW,
        )
        assert out["storage_tier"] == "offline" and out["readability"] == "retrieving"
        assert out["request"]["status"] == "requested"
        assert [o["retrieval_tier"] for o in out["retrieval_options"]] == [
            "Expedited",
            "Standard",
            "Bulk",
        ]
        assert out["locations"][0]["location_id"] == "l1"
