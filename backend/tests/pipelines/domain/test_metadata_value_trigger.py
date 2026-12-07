"""metadata-trigger (metadata-value mode of the compound trigger state machine).

Pins the behaviour the routing work depends on:

* ``once`` — one start per asset, ever: a re-write (same OR different values) never
  starts again once a start has happened.
* ``on_change`` — a start on the first match and on every write that changes a watched
  field; a re-write with the same watched values (only a confidence moved) does nothing.
* every observation records ``previous``/``changed`` relative to what this trigger last
  saw, so a consumer can clean up the old result.
"""

from __future__ import annotations

import pytest
from domain.trigger_conditions import (
    RERUN_ON_CHANGE,
    RERUN_ONCE,
    Observation,
    Predicate,
    TriggerSpec,
    TriggerState,
    TriggerStatus,
    apply_observation,
    mark_started,
    snapshot,
    with_values,
)

TENANT = "t-1"
PIPELINE = "6f1c2a3e-9b7d-4c8e-8a2f-1d3e5b7a9c0d"
TRIGGER = "n_trigger"
ASSET = "asset-0123456789abcdef"
NS = "blk-routing"

WHERE = [
    {"field": "editorialDomain", "op": "in", "values": ["news"]},
    {"field": "editorialDomainConfidence", "op": "gte", "value": 0.9},
]
WATCH = ["editorialDomain", "programForm", "productionStage"]


def _spec(rerun: str = RERUN_ONCE, where=WHERE, watch=WATCH) -> TriggerSpec:
    return TriggerSpec.from_config(
        TRIGGER,
        {
            "mode": "metadata_value",
            "rerun": rerun,
            "conditions": [
                {"id": "routing", "namespace": NS, "where": where, "watchFields": watch}
            ],
        },
    )


def _state(spec: TriggerSpec) -> TriggerState:
    return TriggerState(
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        trigger_instance_id=TRIGGER,
        asset_id=ASSET,
        fingerprint=spec.fingerprint(),
    )


def _labels(domain="news", form="news_form", stage="finished_program", conf=0.95) -> dict:
    return {
        "editorialDomain": domain,
        "programForm": form,
        "productionStage": stage,
        "editorialDomainConfidence": conf,
        "routingModel": "amazon.nova-2-lite-v1:0",
    }


def _observe(spec: TriggerSpec, state: TriggerState, version: int, value: dict):
    cond = spec.conditions[0]
    obs = with_values(cond, Observation(id=NS, version=version), value)
    return apply_observation(spec, state, cond.id, obs)


def _start(state: TriggerState) -> TriggerState:
    return mark_started(state)


# --- predicates --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "values", "expected"),
    [
        ({"field": "a", "op": "eq", "value": "x"}, {"a": "x"}, True),
        ({"field": "a", "op": "ne", "value": "x"}, {"a": "y"}, True),
        ({"field": "a", "op": "in", "values": ["x", "y"]}, {"a": "y"}, True),
        ({"field": "a", "op": "not_in", "values": ["x"]}, {"a": "x"}, False),
        ({"field": "c", "op": "gte", "value": 0.9}, {"c": 0.95}, True),
        ({"field": "c", "op": "lt", "value": 0.9}, {"c": 0.95}, False),
        ({"field": "c", "op": "gte", "value": 0.9}, {"c": "high"}, False),  # fails closed
        ({"field": "a", "op": "eq", "value": "x"}, {}, False),  # missing fails closed
        ({"field": "a", "op": "exists"}, {"a": 1}, True),
        ({"field": "a", "op": "absent"}, {"a": None}, True),
    ],
)
def test_predicates(raw, values, expected) -> None:
    assert Predicate.from_config(raw).holds(values) is expected


def test_compile_refuses_bad_configs() -> None:
    with pytest.raises(ValueError, match="exactly one namespace"):
        TriggerSpec.from_config(TRIGGER, {"mode": "metadata_value", "conditions": []})
    with pytest.raises(ValueError, match="where.*watchFields"):
        TriggerSpec.from_config(
            TRIGGER, {"mode": "metadata_value", "conditions": [{"id": "r", "namespace": NS}]}
        )
    with pytest.raises(ValueError, match="rerun"):
        _spec(rerun="always")
    with pytest.raises(ValueError, match="op"):
        _spec(where=[{"field": "a", "op": "like", "value": "x"}])


def test_rule_listens_to_production_alias_moves_only() -> None:
    ((cid, pattern),) = _spec().event_patterns(TENANT)
    assert cid == "routing"
    assert pattern["detail-type"] == ["MetadataAliasUpdated"]
    assert pattern["detail"] == {
        "tenant_id": [TENANT],
        "namespace": [NS],
        "grain": ["whole"],
        "alias": ["production"],
    }


def test_default_rerun_is_once_and_fingerprint_covers_policy() -> None:
    once = TriggerSpec.from_config(
        TRIGGER,
        {
            "mode": "metadata_value",
            "conditions": [{"id": "routing", "namespace": NS, "watchFields": WATCH}],
        },
    )
    assert once.rerun == RERUN_ONCE
    assert _spec(RERUN_ONCE).fingerprint() != _spec(RERUN_ON_CHANGE).fingerprint()


# --- once ----------------------------------------------------------------------


def test_once_starts_on_first_match_and_never_again() -> None:
    spec = _spec(RERUN_ONCE)
    r = _observe(spec, _state(spec), 1, _labels())
    assert r.became_eligible and r.state.status is TriggerStatus.ELIGIBLE
    started = _start(r.state)

    # Same labels re-written (a re-run of routing): nothing.
    r2 = _observe(spec, started, 2, _labels(conf=0.97))
    assert not r2.became_eligible and r2.state.status is TriggerStatus.STARTED
    # Different labels, still matching: nothing — once is once.
    r3 = _observe(spec, r2.state, 3, _labels(form="long_form"))
    assert not r3.became_eligible and r3.state.status is TriggerStatus.STARTED
    # Stops matching, then matches again: still nothing.
    r4 = _observe(spec, r3.state, 4, _labels(domain="factual"))
    r5 = _observe(spec, r4.state, 5, _labels())
    assert not r4.became_eligible and not r5.became_eligible
    assert r5.state.status is TriggerStatus.STARTED


def test_once_waits_for_the_first_match() -> None:
    spec = _spec(RERUN_ONCE)
    r = _observe(spec, _state(spec), 1, _labels(domain="factual"))
    assert not r.became_eligible and r.state.status is TriggerStatus.PENDING
    # Corrected to news later: this is the first (and only) start.
    r2 = _observe(spec, r.state, 2, _labels())
    assert r2.became_eligible


def test_confidence_below_threshold_does_not_match() -> None:
    spec = _spec(RERUN_ONCE)
    r = _observe(spec, _state(spec), 1, _labels(conf=0.6))
    assert not r.became_eligible and r.state.observed["routing"].matched is False


# --- on_change -------------------------------------------------------------------


def test_on_change_reruns_only_when_a_watched_field_changes() -> None:
    spec = _spec(RERUN_ON_CHANGE)
    r1 = _observe(spec, _state(spec), 1, _labels())
    assert r1.became_eligible
    s = _start(r1.state)

    # Only the (unwatched) confidence and model moved: not a change.
    r2 = _observe(spec, s, 2, {**_labels(conf=0.99), "routingModel": "other"})
    assert not r2.became_eligible and r2.state.status is TriggerStatus.STARTED
    assert r2.state.observed["routing"].changed == ()

    # A watched field changed and the predicate still holds: re-run.
    r3 = _observe(spec, r2.state, 3, _labels(form="long_form"))
    assert r3.became_eligible
    assert r3.state.observed["routing"].changed == ("programForm",)
    assert r3.state.generation != r1.state.generation


def test_on_change_reruns_when_the_predicate_newly_holds() -> None:
    spec = _spec(RERUN_ON_CHANGE)
    s = _start(_observe(spec, _state(spec), 1, _labels()).state)
    off = _observe(spec, s, 2, _labels(domain="factual"))  # stops matching
    assert not off.became_eligible and off.state.status is TriggerStatus.STARTED
    back = _observe(spec, off.state, 3, _labels())  # news again: a real change to act on
    assert back.became_eligible


# --- previous / changed / staleness ----------------------------------------------


def test_previous_and_changed_are_relative_to_the_last_observation() -> None:
    spec = _spec(RERUN_ON_CHANGE)
    r1 = _observe(spec, _state(spec), 4, _labels())
    o1 = r1.state.observed["routing"]
    assert o1.previous_version is None and o1.previous_values is None
    assert set(o1.changed) == set(WATCH)

    r2 = _observe(spec, _start(r1.state), 7, _labels(domain="factual", form="long_form"))
    o2 = r2.state.observed["routing"]
    assert o2.previous_version == 4
    assert o2.previous_values["editorialDomain"] == "news"
    assert o2.values["editorialDomain"] == "factual"
    assert o2.changed == ("editorialDomain", "programForm")


def test_stale_and_duplicate_deliveries_are_ignored() -> None:
    spec = _spec(RERUN_ON_CHANGE)
    r1 = _observe(spec, _state(spec), 5, _labels())
    s = _start(r1.state)
    assert _observe(spec, s, 5, _labels(form="long_form")).stale  # same version redelivered
    assert _observe(spec, s, 3, _labels(form="long_form")).stale  # older version


def test_observation_round_trips_through_persistence() -> None:
    spec = _spec(RERUN_ON_CHANGE)
    r1 = _observe(spec, _state(spec), 1, _labels())
    r2 = _observe(spec, _start(r1.state), 2, _labels(form="long_form"))
    obs = r2.state.observed["routing"]
    assert Observation.from_dict(obs.to_dict()) == obs
    # Floats survive (stored as JSON, not as a DynamoDB number map).
    assert Observation.from_dict(obs.to_dict()).values["editorialDomainConfidence"] == 0.95


def test_snapshot_exposes_current_previous_changed_flat() -> None:
    spec = _spec(RERUN_ON_CHANGE)
    r1 = _observe(spec, _state(spec), 1, _labels())
    r2 = _observe(spec, _start(r1.state), 2, _labels(form="long_form"))
    snap = snapshot(spec, r2.state)
    assert snap["namespace"] == NS and snap["metaVersion"] == 2 and snap["previousVersion"] == 1
    assert snap["current"]["programForm"] == "long_form"
    assert snap["previous"]["programForm"] == "news_form"
    assert snap["changed"] == ["programForm"] and snap["rerun"] == RERUN_ON_CHANGE
    assert snap["conditions"]["routing"]["matched"] is True


def test_only_value_fields_are_kept_on_the_observation() -> None:
    spec = _spec(RERUN_ONCE)
    obs = with_values(
        spec.conditions[0],
        Observation(id=NS, version=1),
        {**_labels(), "routingEvidence": "s3://big/manifest.json"},
    )
    assert "routingEvidence" not in obs.values and "routingModel" not in obs.values
    assert set(obs.values) == set(WATCH) | {"editorialDomainConfidence"}
