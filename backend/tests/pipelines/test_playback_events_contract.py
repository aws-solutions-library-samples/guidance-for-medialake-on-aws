"""Playback canonical-event contract tests."""

from __future__ import annotations

import pytest
from domain.playback_events import (
    ALL_EVENT_TYPES,
    DISPATCHER_EVENT_TYPES,
    ERROR_CATEGORIES,
    PROCESSOR_EVENT_TYPES,
    PROJECTION_STATUSES,
    SFN_INGEST_EVENT_TYPES,
    artifact_fact_discriminator,
    build_event_document,
    compute_event_id,
    status_category_for,
)


class TestEventIdentity:
    """Deterministic, collision-safe event identity."""

    _BASE = {
        "tenant_id": "t-1",
        "execution_id": "exec-1",
        "redrive_epoch": 0,
        "source": "sfn_history",
        "source_identity": "27",
        "event_type": "step.completed",
    }

    def test_deterministic(self):
        assert compute_event_id(**self._BASE) == compute_event_id(**self._BASE)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("tenant_id", "t-2"),
            ("execution_id", "exec-2"),
            ("redrive_epoch", 1),
            ("source", "workflow_eventbridge"),
            ("source_identity", "28"),
            ("event_type", "step.failed"),
            ("fact_discriminator", "nr-1|status"),
        ],
    )
    def test_every_component_changes_identity(self, field, value):
        assert compute_event_id(**{**self._BASE, field: value}) != compute_event_id(**self._BASE)

    def test_no_concatenation_ambiguity(self):
        """'a'+'bc' must not collide with 'ab'+'c' across adjacent components."""
        a = compute_event_id(**{**self._BASE, "source": "a", "source_identity": "bc"})
        b = compute_event_id(**{**self._BASE, "source": "ab", "source_identity": "c"})
        assert a != b

    def test_unknown_event_type_rejected(self):
        with pytest.raises(ValueError, match="Unknown event_type"):
            compute_event_id(**{**self._BASE, "event_type": "step.imagined"})

    def test_missing_source_identity_rejected(self):
        with pytest.raises(ValueError, match="source_identity"):
            compute_event_id(**{**self._BASE, "source_identity": ""})


class TestArtifactIdentity:
    """Array position is not identity."""

    _FULL = {
        "asset_id": "a-1",
        "representation_id": "r-1",
        "version_id": "01VER3",
        "node_run_id": "nr-1",
    }

    def test_full_identity_uses_components(self):
        assert artifact_fact_discriminator(self._FULL) == "a-1\x1fr-1\x1f01VER3\x1fnr-1"

    def test_two_refs_from_one_modify_are_distinct(self):
        other = {**self._FULL, "representation_id": "r-2"}
        assert artifact_fact_discriminator(self._FULL) != artifact_fact_discriminator(other)

    def test_partial_ref_falls_back_to_canonical_hash(self):
        partial = {"asset_id": "a-1", "s3_uri": "s3://b/k"}
        disc = artifact_fact_discriminator(partial)
        assert disc.startswith("ref:")
        # Deterministic + insensitive to null-vs-absent noise and key order.
        noisy = {"s3_uri": "s3://b/k", "asset_id": "a-1", "version_id": None, "tags": []}
        assert artifact_fact_discriminator(noisy) == disc

    def test_distinct_partial_refs_get_distinct_identity(self):
        one = artifact_fact_discriminator({"s3_uri": "s3://b/k1"})
        two = artifact_fact_discriminator({"s3_uri": "s3://b/k2"})
        assert one != two


class TestTaxonomies:
    """Closed vocabularies, exact category mapping."""

    def test_status_category_mapping(self):
        assert status_category_for("queued") == "queued"
        assert status_category_for("running") == "active"
        assert status_category_for("succeeded") == "terminal_success"
        assert status_category_for("cached") == "terminal_success"
        assert status_category_for("failed") == "terminal_failure"
        assert status_category_for("timed_out") == "terminal_failure"
        assert status_category_for("aborted") == "terminal_neutral"

    def test_every_projection_status_maps(self):
        for status in PROJECTION_STATUSES:
            assert status_category_for(status)

    def test_unknown_status_raises(self):
        with pytest.raises(ValueError, match="Unknown projection status"):
            status_category_for("pending")

    def test_error_categories_match_contract_error_classes(self):
        """One platform-wide vocabulary — the error-classes taxonomy verbatim."""
        from domain.error_classes import ERROR_CLASS_BY_TYPE

        assert frozenset(ERROR_CLASS_BY_TYPE.values()) == ERROR_CATEGORIES

    def test_ownership_groups_are_disjoint_and_complete(self):
        assert not (PROCESSOR_EVENT_TYPES & SFN_INGEST_EVENT_TYPES)
        assert not (PROCESSOR_EVENT_TYPES & DISPATCHER_EVENT_TYPES)
        assert not (SFN_INGEST_EVENT_TYPES & DISPATCHER_EVENT_TYPES)
        assert (
            ALL_EVENT_TYPES
            == PROCESSOR_EVENT_TYPES | SFN_INGEST_EVENT_TYPES | DISPATCHER_EVENT_TYPES
        )


class TestEnvelope:
    """Strict document assembly."""

    _BASE = {
        "event_type": "step.completed",
        "tenant_id": "t-1",
        "execution_id": "exec-1",
        "redrive_epoch": 0,
        "event_producer": "sfn_events_ingest",
        "fact_origin": "sfn_history",
        "source": "sfn_history",
        "source_identity": "27",
        "timestamp": "2026-08-08T22:03:12.921Z",
        "timestamp_source": "sfn_history",
    }

    def test_envelope_shape(self):
        doc = build_event_document(
            **self._BASE,
            step_name="image_proxy",
            execution_sequence=27,
            previous_source_event_id="26",
        )
        assert doc["schema_id"] == "ml.pipeline-execution-event"
        assert doc["schema_version"] == 1
        assert doc["@timestamp"] == "2026-08-08T22:03:12.921Z"
        assert doc["execution_sequence"] == 27
        assert doc["previous_source_event_id"] == "26"
        assert len(doc["event_id"]) == 64

    def test_none_fields_omitted_never_null(self):
        doc = build_event_document(**self._BASE, step_name=None, error_category=None)
        assert "step_name" not in doc
        assert "error_category" not in doc

    def test_unknown_field_rejected(self):
        with pytest.raises(ValueError, match="strict event contract"):
            build_event_document(**self._BASE, surprise_field="x")

    def test_unknown_vocab_values_rejected(self):
        with pytest.raises(ValueError, match="Unknown event_producer"):
            build_event_document(**{**self._BASE, "event_producer": "some_lambda"})
        with pytest.raises(ValueError, match="Unknown fact_origin"):
            build_event_document(**{**self._BASE, "fact_origin": "somewhere"})
        with pytest.raises(ValueError, match="Unknown timestamp_source"):
            build_event_document(**{**self._BASE, "timestamp_source": "guessed"})
        with pytest.raises(ValueError, match="Unknown error_category"):
            build_event_document(**self._BASE, error_category="oops")

    def test_fact_discriminator_disambiguates_one_source_event(self):
        """One MODIFY yielding two artifact.produced events → distinct ids."""
        base = {
            **self._BASE,
            "event_type": "artifact.produced",
            "event_producer": "dynamodb_stream_dispatcher",
            "fact_origin": "node_middleware",
            "source": "dynamodb_stream",
        }
        ref1 = artifact_fact_discriminator(
            {"asset_id": "a", "representation_id": "r1", "version_id": "01VER1", "node_run_id": "n"}
        )
        ref2 = artifact_fact_discriminator(
            {"asset_id": "a", "representation_id": "r2", "version_id": "01VER1", "node_run_id": "n"}
        )
        d1 = build_event_document(**base, fact_discriminator=ref1)
        d2 = build_event_document(**base, fact_discriminator=ref2)
        assert d1["event_id"] != d2["event_id"]
