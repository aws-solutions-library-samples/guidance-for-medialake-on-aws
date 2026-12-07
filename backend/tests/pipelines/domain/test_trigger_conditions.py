"""Compound-trigger state machine — the failure windows the design exists for.

Every test here is a pure function call: no AWS, no clock. The windows are the
ones the adversarial review enumerated: both orders, concurrent
deliveries, duplicate delivery, stale event after a newer version, candidate then
promotion, rollback, superseded representation, config reconfiguration, re-run on
advance, and the lease.
"""

from __future__ import annotations

import pytest
from domain.trigger_conditions import (
    UNMET_PAIRING,
    Condition,
    ConditionKind,
    Observation,
    PairingViolation,
    TriggerSpec,
    TriggerState,
    TriggerStatus,
    acquire_start_lease,
    apply_observation,
    evaluate_explicit_start,
    execution_name_for,
    fill_unpinned_versions,
    mark_started,
    metadata_trigger_config,
    observation_from_asset_read,
    observation_from_event,
    snapshot,
    unpinned_representations,
)

TENANT = "t-1"
PIPELINE = "6f1c2a3e-9b7d-4c8e-8a2f-1d3e5b7a9c0d"  # 36 chars like a real id
TRIGGER = "n_trigger"
ASSET = "asset-0123456789abcdef"

CONFIG = {
    "conditions": [
        {
            "id": "proxy",
            "kind": "representation",
            "purposes": ["proxy/viewing"],
            "componentKinds": ["video"],
        },
        {
            "id": "diarization",
            "kind": "metadata",
            "namespace": "speech.diarization",
            "grain": "whole",
            "alias": "production",
        },
    ],
    "pairing": {"requireSharedSource": True},
}


def _spec(**overrides) -> TriggerSpec:
    cfg = {**CONFIG, **overrides}
    return TriggerSpec.from_config(TRIGGER, cfg)


def _fresh(spec: TriggerSpec) -> TriggerState:
    return TriggerState(
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        trigger_instance_id=TRIGGER,
        asset_id=ASSET,
        fingerprint=spec.fingerprint(),
    )


def _proxy_event(
    *,
    detail_type: str = "RepresentationRegistered",
    rep_id: str = "rep-proxy",
    version_id: str = "ver-1",
    previous_version_id: str = "",
    derived_from: str = "rep-src",
    kind: str = "video",
    purposes: list[str] | None = None,
) -> dict:
    return {
        "source": "media-lake.assets",
        "detail-type": detail_type,
        "detail": {
            "tenant_id": TENANT,
            "asset_id": ASSET,
            "representation_id": rep_id,
            "version_id": version_id,
            "previous_version_id": previous_version_id,
            "purposes": purposes or ["proxy/viewing"],
            "components": [{"component_id": "c1", "kind": kind, "format": "mp4"}],
            "content_hash": f"hash-{rep_id}-{version_id}",
            "derived_from": {"representationId": derived_from},
            "event_id": f"ev-{rep_id}-{version_id}",
        },
    }


def _meta_event(
    *,
    detail_type: str = "AssetMetadataUpdated",
    version: int = 1,
    alias: str = "production",
    namespace: str = "speech.diarization",
    grain: str = "whole",
) -> dict:
    detail = {
        "tenant_id": TENANT,
        "asset_id": ASSET,
        "namespace": namespace,
        "grain": grain,
        "alias": alias,
        "event_id": f"ev-meta-{version}",
    }
    if detail_type == "AssetMetadataUpdated":
        detail["meta_version"] = version
    else:
        detail["to_version"] = version
        detail["action"] = "promoted"
    return {"source": "media-lake.assets", "detail-type": detail_type, "detail": detail}


def _apply_event(spec: TriggerSpec, state: TriggerState, event: dict) -> TriggerState:
    for cond in spec.conditions:
        obs = observation_from_event(cond, event)
        if obs is not None:
            state = apply_observation(spec, state, cond.id, obs).state
    return state


# ---------------------------------------------------------------------------
# Compilation
# ---------------------------------------------------------------------------


class TestSpecCompilation:
    def test_requires_two_conditions_with_unique_ids(self):
        with pytest.raises(ValueError, match="at least two"):
            TriggerSpec.from_config(TRIGGER, {"conditions": CONFIG["conditions"][:1]})
        dup = {"conditions": [CONFIG["conditions"][0], CONFIG["conditions"][0]]}
        with pytest.raises(ValueError, match="unique"):
            TriggerSpec.from_config(TRIGGER, dup)

    def test_representation_condition_needs_purposes(self):
        with pytest.raises(ValueError, match="purposes"):
            Condition.from_config({"id": "x", "kind": "representation"})

    def test_metadata_condition_needs_namespace(self):
        with pytest.raises(ValueError, match="namespace"):
            Condition.from_config({"id": "x", "kind": "metadata"})

    def test_one_rule_per_condition_covering_both_event_types(self):
        patterns = dict(_spec().event_patterns(TENANT))
        assert set(patterns) == {"proxy", "diarization"}
        proxy = patterns["proxy"]
        assert proxy["source"] == ["media-lake.assets"]
        assert set(proxy["detail-type"]) == {"RepresentationRegistered", "RepresentationSuperseded"}
        assert proxy["detail"]["tenant_id"] == [TENANT]
        assert proxy["detail"]["purposes"] == ["proxy/viewing"]
        assert proxy["detail"]["components"] == {"kind": ["video"]}
        meta = patterns["diarization"]
        assert set(meta["detail-type"]) == {"AssetMetadataUpdated", "MetadataAliasUpdated"}
        assert meta["detail"]["namespace"] == ["speech.diarization"]
        assert meta["detail"]["alias"] == ["production"]

    def test_fingerprint_changes_when_a_condition_changes(self):
        a = _spec().fingerprint()
        changed = {
            "conditions": [
                {**CONFIG["conditions"][0], "purposes": ["proxy/editing"]},
                CONFIG["conditions"][1],
            ]
        }
        assert TriggerSpec.from_config(TRIGGER, changed).fingerprint() != a


# ---------------------------------------------------------------------------
# Matching mirrors the pattern
# ---------------------------------------------------------------------------


class TestMatchingMirrorsPattern:
    def test_proxy_matches_registered_and_superseded(self):
        cond = _spec().conditions[0]
        assert cond.matches(_proxy_event())
        assert cond.matches(
            _proxy_event(
                detail_type="RepresentationSuperseded",
                version_id="ver-2",
                previous_version_id="ver-1",
            )
        )

    def test_proxy_rejects_wrong_purpose_or_component_kind(self):
        cond = _spec().conditions[0]
        assert not cond.matches(_proxy_event(purposes=["still/thumbnail"]))
        assert not cond.matches(_proxy_event(kind="audio"))

    def test_metadata_matches_written_and_promoted_but_not_candidate(self):
        cond = _spec().conditions[1]
        assert cond.matches(_meta_event())
        assert cond.matches(_meta_event(detail_type="MetadataAliasUpdated", version=2))
        assert not cond.matches(_meta_event(alias="candidate"))
        assert not cond.matches(_meta_event(namespace="diarization"))
        assert not cond.matches(_meta_event(grain="segment"))

    def test_wrong_source_never_matches(self):
        ev = _proxy_event()
        ev["source"] = "media-lake.connectors"
        assert not _spec().conditions[0].matches(ev)


# ---------------------------------------------------------------------------
# Order independence and exactly-once eligibility
# ---------------------------------------------------------------------------


class TestOrderIndependence:
    def test_proxy_then_diarization_becomes_eligible_once(self):
        spec = _spec()
        s = _fresh(spec)
        r1 = apply_observation(
            spec, s, "proxy", observation_from_event(spec.conditions[0], _proxy_event())
        )
        assert r1.state.status is TriggerStatus.PENDING
        assert not r1.became_eligible
        r2 = apply_observation(
            spec, r1.state, "diarization", observation_from_event(spec.conditions[1], _meta_event())
        )
        assert r2.became_eligible
        assert r2.state.status is TriggerStatus.ELIGIBLE
        assert r2.state.generation
        assert r2.state.execution_name == execution_name_for(PIPELINE, ASSET, r2.state.generation)

    def test_diarization_then_proxy_yields_the_same_generation(self):
        spec = _spec()
        a = _apply_event(spec, _fresh(spec), _proxy_event())
        a = _apply_event(spec, a, _meta_event())
        b = _apply_event(spec, _fresh(spec), _meta_event())
        b = _apply_event(spec, b, _proxy_event())
        assert a.generation == b.generation
        assert a.execution_name == b.execution_name

    def test_duplicate_delivery_of_the_same_fact_is_stale_not_a_second_start(self):
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event())
        s = _apply_event(spec, s, _meta_event())
        gen = s.generation
        again = apply_observation(
            spec, s, "proxy", observation_from_event(spec.conditions[0], _proxy_event())
        )
        assert again.stale
        assert not again.became_eligible
        assert again.state.generation == gen

    def test_execution_name_fits_step_functions_limit(self):
        name = execution_name_for(PIPELINE, ASSET, "f" * 64)
        assert len(name) == 66 <= 80


# ---------------------------------------------------------------------------
# Versions: stale, advance, rollback
# ---------------------------------------------------------------------------


class TestVersioning:
    def test_stale_event_after_newer_version_is_ignored(self):
        spec = _spec()
        s = _apply_event(
            spec,
            _fresh(spec),
            _proxy_event(
                detail_type="RepresentationSuperseded",
                version_id="ver-2",
                previous_version_id="ver-1",
            ),
        )
        r = apply_observation(
            spec,
            s,
            "proxy",
            observation_from_event(spec.conditions[0], _proxy_event(version_id="ver-1")),
        )
        assert r.stale
        assert r.state.observed["proxy"].version_id == "ver-2"

    def test_a_repeat_of_the_same_version_id_is_stale(self):
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event(version_id="ver-2"))
        r = apply_observation(
            spec,
            s,
            "proxy",
            observation_from_event(spec.conditions[0], _proxy_event(version_id="ver-2")),
        )
        assert r.stale

    def test_an_unrelated_version_id_is_newer(self):
        """Version ids are opaque: anything that is neither the held id nor the one it
        replaced is a version this condition has not seen."""
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event(version_id="ver-b"))
        r = apply_observation(
            spec,
            s,
            "proxy",
            observation_from_event(spec.conditions[0], _proxy_event(version_id="ver-a")),
        )
        assert not r.stale
        assert r.state.observed["proxy"].version_id == "ver-a"

    def test_superseded_proxy_advances_and_rearms_a_started_row(self):
        """Re-run semantics (decision 4): a newer condition re-runs everything."""
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event())
        s = _apply_event(spec, s, _meta_event())
        started = mark_started(s)
        gen1 = started.generation

        r = apply_observation(
            spec,
            started,
            "proxy",
            observation_from_event(
                spec.conditions[0],
                _proxy_event(
                    detail_type="RepresentationSuperseded",
                    version_id="ver-2",
                    previous_version_id="ver-1",
                ),
            ),
        )
        assert r.became_eligible
        assert r.state.status is TriggerStatus.ELIGIBLE
        assert r.state.generation != gen1
        assert r.state.started_generation == gen1  # history kept

    def test_candidate_write_then_promotion(self):
        """A governed namespace: the write is a candidate (filtered out by the rule),
        the promotion is what the trigger sees."""
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event())
        assert observation_from_event(spec.conditions[1], _meta_event(alias="candidate")) is None
        s = _apply_event(spec, s, _meta_event(detail_type="MetadataAliasUpdated", version=3))
        assert s.status is TriggerStatus.ELIGIBLE
        assert s.observed["diarization"].version == 3

    def test_rollback_to_a_lower_version_is_recorded_as_stale(self):
        """Alias rollback emits to_version lower than what we hold; we do not regress."""
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _meta_event(version=5))
        r = apply_observation(
            spec,
            s,
            "diarization",
            observation_from_event(
                spec.conditions[1], _meta_event(detail_type="MetadataAliasUpdated", version=4)
            ),
        )
        assert r.stale

    def test_a_different_representation_under_the_same_purpose_is_new(self):
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event(rep_id="rep-a", version_id="ver-3"))
        r = apply_observation(
            spec,
            s,
            "proxy",
            observation_from_event(
                spec.conditions[0], _proxy_event(rep_id="rep-b", version_id="ver-1")
            ),
        )
        assert not r.stale
        assert r.state.observed["proxy"].id == "rep-b"


# ---------------------------------------------------------------------------
# Pairing and reconfiguration
# ---------------------------------------------------------------------------


class TestPairingAndReconfiguration:
    def test_requires_shared_source_when_asked(self):
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event(derived_from="rep-src-v1"))
        ev = _meta_event()
        ev["detail"]["derived_from"] = "rep-src-v2"
        r = apply_observation(
            spec, s, "diarization", observation_from_event(spec.conditions[1], ev)
        )
        assert r.pairing_violation
        assert not r.became_eligible
        assert r.state.status is TriggerStatus.PENDING

    def test_missing_lineage_cannot_contradict(self):
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event(derived_from="rep-src"))
        s = _apply_event(spec, s, _meta_event())  # no derived_from on the metadata event
        assert s.status is TriggerStatus.ELIGIBLE

    def test_pairing_off_ignores_lineage(self):
        spec = _spec(pairing={"requireSharedSource": False})
        s = _apply_event(spec, _fresh(spec), _proxy_event(derived_from="a"))
        ev = _meta_event()
        ev["detail"]["derived_from"] = "b"
        s = _apply_event(spec, s, ev)
        assert s.status is TriggerStatus.ELIGIBLE

    def test_config_change_discards_prior_observations(self):
        old = _spec()
        s = _apply_event(old, _fresh(old), _proxy_event())
        new = _spec(
            conditions=[
                {**CONFIG["conditions"][0], "purposes": ["proxy/viewing", "proxy/editing"]},
                CONFIG["conditions"][1],
            ]
        )
        r = apply_observation(
            new, s, "diarization", observation_from_event(new.conditions[1], _meta_event())
        )
        # The proxy observation was taken under the OLD fingerprint; it does not count.
        assert r.state.status is TriggerStatus.PENDING
        assert set(r.state.observed) == {"diarization"}
        assert r.state.fingerprint == new.fingerprint()


# ---------------------------------------------------------------------------
# Lease and start
# ---------------------------------------------------------------------------


class TestLease:
    def _eligible(self) -> tuple[TriggerSpec, TriggerState]:
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event())
        s = _apply_event(spec, s, _meta_event())
        assert s.status is TriggerStatus.ELIGIBLE
        return spec, s

    def test_eligible_row_can_be_leased_once(self):
        _, s = self._eligible()
        leased = acquire_start_lease(
            s, owner="w1", now_iso="2026-01-01T00:00:00Z", lease_until_iso="2026-01-01T00:02:00Z"
        )
        assert leased is not None
        assert leased.status is TriggerStatus.PENDING_START
        assert leased.attempts == 1
        # A second starter while the lease is live gets nothing.
        assert (
            acquire_start_lease(
                leased,
                owner="w2",
                now_iso="2026-01-01T00:01:00Z",
                lease_until_iso="2026-01-01T00:03:00Z",
            )
            is None
        )

    def test_expired_lease_is_reacquired_for_the_same_start(self):
        """A crashed starter's lease expires; the retry resumes the SAME execution name."""
        _, s = self._eligible()
        leased = acquire_start_lease(
            s, owner="w1", now_iso="2026-01-01T00:00:00Z", lease_until_iso="2026-01-01T00:02:00Z"
        )
        retaken = acquire_start_lease(
            leased,
            owner="w2",
            now_iso="2026-01-01T00:02:01Z",
            lease_until_iso="2026-01-01T00:04:01Z",
        )
        assert retaken is not None
        assert retaken.attempts == 2
        assert retaken.execution_name == s.execution_name
        assert retaken.generation == s.generation

    def test_pending_and_started_rows_cannot_be_leased(self):
        spec = _spec()
        pending = _apply_event(spec, _fresh(spec), _proxy_event())
        assert acquire_start_lease(pending, owner="w", now_iso="x", lease_until_iso="y") is None
        _, eligible = self._eligible()
        started = mark_started(eligible)
        assert acquire_start_lease(started, owner="w", now_iso="x", lease_until_iso="y") is None

    def test_mark_started_records_generation_and_clears_lease(self):
        _, s = self._eligible()
        leased = acquire_start_lease(s, owner="w1", now_iso="a", lease_until_iso="b")
        started = mark_started(leased)
        assert started.status is TriggerStatus.STARTED
        assert started.started_generation == s.generation
        assert started.lease_owner == ""


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


class TestSnapshot:
    def test_snapshot_pins_exact_versions(self):
        spec = _spec()
        s = _apply_event(spec, _fresh(spec), _proxy_event(rep_id="rep-p", version_id="ver-3"))
        s = _apply_event(spec, s, _meta_event(version=7))
        snap = snapshot(spec, s)
        assert snap["generation"] == s.generation
        assert snap["conditions"]["proxy"] == {
            "representationId": "rep-p",
            "versionId": "ver-3",
            "contentHash": "hash-rep-p-ver-3",
            "derivedFrom": "rep-src",
        }
        assert snap["conditions"]["diarization"] == {
            "namespace": "speech.diarization",
            "metaVersion": 7,
            "derivedFrom": "",
        }


class TestUnpinnedRecordedVersions:
    """A row recorded before representation version ids snapshots ``versionId: ""``."""

    def _legacy_row(self, spec: TriggerSpec) -> TriggerState:
        s = _apply_event(spec, _fresh(spec), _proxy_event(rep_id="rep-p", version_id=""))
        return _apply_event(spec, s, _meta_event(version=2))

    def test_an_empty_recorded_version_is_unpinned(self):
        spec = _spec()
        assert unpinned_representations(spec, self._legacy_row(spec)) == ("proxy",)
        pinned = _apply_event(spec, _fresh(spec), _proxy_event(rep_id="rep-p"))
        assert unpinned_representations(spec, pinned) == ()

    def test_the_same_representation_read_now_fills_the_version_without_a_new_generation(self):
        spec = _spec()
        row = self._legacy_row(spec)
        read = Observation(id="rep-p", version=0, version_id="ver-9")
        filled = fill_unpinned_versions(spec, row, {"proxy": read, "diarization": None})
        assert snapshot(spec, filled)["conditions"]["proxy"]["versionId"] == "ver-9"
        assert filled.generation == row.generation
        assert filled.observed["proxy"].content_hash == row.observed["proxy"].content_hash
        assert filled.observed["diarization"] == row.observed["diarization"]
        # The event that later announces that version is a repeat, not a re-run.
        later = observation_from_event(
            spec.conditions[0], _proxy_event(rep_id="rep-p", version_id="ver-9")
        )
        assert apply_observation(spec, filled, "proxy", later).stale

    def test_a_different_representation_does_not_fill_the_gap(self):
        spec = _spec()
        row = self._legacy_row(spec)
        other = Observation(id="rep-other", version=0, version_id="ver-9")
        assert fill_unpinned_versions(spec, row, {"proxy": other}) == row
        assert fill_unpinned_versions(spec, row, {"proxy": None}) == row


def test_pairing_violation_type_is_exported():
    assert issubclass(PairingViolation, Exception)
    assert ConditionKind("metadata") is ConditionKind.METADATA
    assert Observation(id="x", version=1).is_newer_than(None)


# ---------------------------------------------------------------------------
# Explicit starts (Re-run, run group, manual trigger)
# ---------------------------------------------------------------------------


def _asset_read(*representations: dict) -> dict:
    """``GET assets/{id}?include=representations`` data, camelCase as the API returns it."""
    return {"assetId": ASSET, "representations": list(representations)}


def _rep(
    rep_id: str = "rep-proxy",
    *,
    version_id: str = "ver-1",
    updated_at: str = "2026-10-01T00:00:00Z",
    purposes: tuple[str, ...] = ("proxy/viewing",),
    kind: str = "video",
    derived_from: str | None = "rep-src",
) -> dict:
    return {
        "representationId": rep_id,
        "versionId": version_id,
        "updatedAt": updated_at,
        "purposes": list(purposes),
        "components": [{"componentId": "c1", "kind": kind}],
        **({"derivedFrom": {"representationId": derived_from}} if derived_from else {}),
    }


def _metadata_read(active: int | None = 4, *, values: dict | None = None) -> dict:
    """``GET assets/{id}/metadata`` data."""
    return {
        "namespaces": [{"namespace": "speech.diarization", "activeVersion": active}],
        "metadata": {"speech.diarization": values or {}},
    }


class TestObservationFromAssetRead:
    def test_representation_takes_the_most_recently_updated_matching_version(self):
        proxy = _spec().conditions[0]
        obs = observation_from_asset_read(
            proxy,
            asset=_asset_read(
                _rep("rep-old", version_id="ver-z", updated_at="2026-10-01T00:00:00Z"),
                _rep("rep-new", version_id="ver-a", updated_at="2026-10-03T00:00:00Z"),
                _rep(
                    "rep-thumb",
                    version_id="ver-q",
                    updated_at="2026-10-09T00:00:00Z",
                    purposes=("thumbnail",),
                ),
            ),
            seen_at="2026-10-21T00:00:00Z",
            event_id="explicit-start",
        )
        assert obs == Observation(
            id="rep-new",
            version=0,
            version_id="ver-a",
            derived_from="rep-src",
            event_id="explicit-start",
            seen_at="2026-10-21T00:00:00Z",
        )

    def test_representation_respects_component_kinds(self):
        proxy = _spec().conditions[0]
        assert observation_from_asset_read(proxy, asset=_asset_read(_rep(kind="audio"))) is None

    def test_metadata_needs_a_production_version(self):
        diar = _spec().conditions[1]
        assert observation_from_asset_read(diar, metadata=_metadata_read(4)).version == 4
        assert observation_from_asset_read(diar, metadata=_metadata_read(None)) is None
        assert observation_from_asset_read(diar, metadata={"namespaces": []}) is None

    def test_metadata_value_condition_carries_the_values_it_read(self):
        spec = TriggerSpec.from_config(
            TRIGGER,
            metadata_trigger_config(
                {
                    "namespace": "speech.diarization",
                    "where": [{"field": "speakers", "op": "gte", "value": 2}],
                }
            ),
        )
        obs = observation_from_asset_read(
            spec.conditions[0], metadata=_metadata_read(4, values={"speakers": 3, "x": 1})
        )
        assert obs.values == {"speakers": 3}
        assert obs.matched is True


class TestEvaluateExplicitStart:
    def _decide(self, spec: TriggerSpec, **observed):
        return evaluate_explicit_start(
            spec, tenant_id=TENANT, pipeline_id=PIPELINE, asset_id=ASSET, observed=observed
        )

    def test_every_condition_holding_is_satisfied_and_snapshots_like_an_automatic_start(self):
        spec = _spec()
        decision = self._decide(
            spec,
            proxy=Observation(id="rep-p", version=0, version_id="ver-3", derived_from="rep-src"),
            diarization=Observation(id="speech.diarization", version=7),
        )
        assert decision.satisfied
        assert decision.state.status is TriggerStatus.ELIGIBLE
        snap = snapshot(spec, decision.state)
        assert snap["conditions"]["proxy"]["representationId"] == "rep-p"
        assert snap["conditions"]["diarization"]["metaVersion"] == 7
        assert snap["generation"] == decision.state.generation != ""

    def test_a_missing_condition_is_named(self):
        decision = self._decide(
            _spec(), proxy=Observation(id="rep-p", version=0, version_id="ver-1"), diarization=None
        )
        assert not decision.satisfied
        assert decision.unmet == ("diarization",)
        assert decision.state.generation == ""

    def test_pairing_refuses_two_different_sources(self):
        decision = self._decide(
            _spec(),
            proxy=Observation(id="rep-p", version=0, version_id="ver-1", derived_from="rep-a"),
            diarization=Observation(id="speech.diarization", version=1, derived_from="rep-b"),
        )
        assert decision.unmet == (UNMET_PAIRING,)

    def test_metadata_value_where_must_hold_but_the_rerun_policy_does_not_apply(self):
        spec = TriggerSpec.from_config(
            TRIGGER,
            metadata_trigger_config(
                {
                    "namespace": "speech.diarization",
                    "rerun": "once",
                    "where": [{"field": "speakers", "op": "gte", "value": 2}],
                }
            ),
        )
        cond = spec.conditions[0]
        below = observation_from_asset_read(cond, metadata=_metadata_read(values={"speakers": 1}))
        above = observation_from_asset_read(cond, metadata=_metadata_read(values={"speakers": 2}))
        assert self._decide(spec, metadata=below).unmet == ("where:metadata",)
        # `rerun: once` governs which writes start the pipeline on their own; a person
        # asking for a start is not a write.
        assert self._decide(spec, metadata=above).satisfied


# ---------------------------------------------------------------------------
# ``where`` on an asset-conditions metadata condition
# ---------------------------------------------------------------------------

ROUTED_CONFIG = {
    "conditions": [
        {
            "id": "proxy",
            "kind": "representation",
            "purposes": ["proxy/viewing"],
            "componentKinds": ["video"],
        },
        {
            "id": "transcript",
            "kind": "representation",
            "purposes": ["text/transcript"],
            "componentKinds": ["text"],
        },
        {"id": "diar", "kind": "metadata", "namespace": "speech.diarization"},
        {
            "id": "routing",
            "kind": "metadata",
            "namespace": "blk-content-routing",
            "where": [{"field": "editorialDomain", "op": "in", "values": ["news"]}],
        },
    ],
    "pairing": {},
}


class TestWhereOnAssetConditions:
    """The routed lower-third consumer: routing counts only when it says news."""

    def _spec(self) -> TriggerSpec:
        return TriggerSpec.from_config(TRIGGER, ROUTED_CONFIG)

    def _routing(self, spec: TriggerSpec, version: int, domain: str) -> Observation:
        from domain.trigger_conditions import with_values

        cond = next(c for c in spec.conditions if c.id == "routing")
        obs = Observation(id="blk-content-routing", version=version)
        return with_values(cond, obs, {"editorialDomain": domain, "programForm": "x"})

    def _three_seen(self, spec: TriggerSpec) -> TriggerState:
        state = _fresh(spec)
        for cid, obs in (
            ("proxy", Observation(id="rep-proxy", version=1)),
            ("transcript", Observation(id="rep-tx", version=1)),
            ("diar", Observation(id="speech.diarization", version=1)),
        ):
            state = apply_observation(spec, state, cid, obs).state
        return state

    def test_the_routing_condition_compiles_its_where(self):
        cond = self._spec().conditions[3]
        assert cond.value_fields == ("editorialDomain",)
        assert cond.where[0].values == ("news",)

    def test_an_unmatched_routing_observation_keeps_the_row_pending(self):
        spec = self._spec()
        result = apply_observation(
            spec, self._three_seen(spec), "routing", self._routing(spec, 1, "scripted")
        )
        assert set(result.state.observed) == {"proxy", "transcript", "diar", "routing"}
        assert result.state.status is TriggerStatus.PENDING
        assert result.state.generation == ""
        assert not result.became_eligible

    def test_a_newer_matched_routing_observation_makes_it_eligible(self):
        spec = self._spec()
        state = apply_observation(
            spec, self._three_seen(spec), "routing", self._routing(spec, 1, "factual")
        ).state
        result = apply_observation(spec, state, "routing", self._routing(spec, 2, "news"))
        assert result.became_eligible
        assert result.state.status is TriggerStatus.ELIGIBLE
        assert result.state.generation

    def test_a_matched_routing_observation_on_first_sight_is_eligible(self):
        spec = self._spec()
        result = apply_observation(
            spec, self._three_seen(spec), "routing", self._routing(spec, 1, "news")
        )
        assert result.became_eligible

    def test_explicit_start_reports_the_unmet_where(self):
        spec = self._spec()
        observed = {
            "proxy": Observation(id="rep-proxy", version=1),
            "transcript": Observation(id="rep-tx", version=1),
            "diar": Observation(id="speech.diarization", version=1),
            "routing": self._routing(spec, 1, "scripted"),
        }
        decision = evaluate_explicit_start(
            spec, tenant_id=TENANT, pipeline_id=PIPELINE, asset_id=ASSET, observed=observed
        )
        assert decision.unmet == ("where:routing",)
        observed["routing"] = self._routing(spec, 1, "news")
        assert evaluate_explicit_start(
            spec, tenant_id=TENANT, pipeline_id=PIPELINE, asset_id=ASSET, observed=observed
        ).satisfied

    def test_explicit_start_reads_the_routing_values(self):
        spec = self._spec()
        cond = spec.conditions[3]
        read = {
            "namespaces": [{"namespace": "blk-content-routing", "activeVersion": 2}],
            "metadata": {"blk-content-routing": {"editorialDomain": "scripted"}},
        }
        obs = observation_from_asset_read(cond, metadata=read)
        assert obs is not None and obs.matched is False

    def test_a_spec_without_where_keeps_its_fingerprint_and_generation(self):
        """Pinned from main before ``where`` counted on asset-conditions: unchanged."""
        spec = _spec()
        assert spec.fingerprint() == (
            "9ab33c2013f07a1cbaba4e5d74e531eb9edb6b85012d4f825c2cc68fb0adc2fa"
        )
        state = apply_observation(
            spec,
            _fresh(spec),
            "proxy",
            Observation(id="rep-proxy", version=1, content_hash="hash-rep-proxy-1"),
        ).state
        result = apply_observation(
            spec, state, "diarization", Observation(id="speech.diarization", version=1)
        )
        assert result.became_eligible
        assert result.state.generation == (
            "ccff0a2aad4d4e4ec098243c7fd24a3e92ee73285e6c3689fd6ecaf3f88464d0"
        )
