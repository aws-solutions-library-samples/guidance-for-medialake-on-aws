"""Segment plane domain logic — timeline-metadata-model (R1/R2/R3/R4).

Pins the pure core: OTIO range validation, content-addressed deterministic
ids, row build/projection, strict batch validation with EVERY failure named,
the dotted-prefix group fallback, and the id-level version diff.
"""

from __future__ import annotations

import pytest
from domain.segment_service import (
    build_segment_row,
    derive_group,
    deterministic_segment_id,
    diff_segment_versions,
    group_alias_map,
    project_segment_row,
    range_to_ms,
    segments_overlap,
    validate_batch_items,
    validate_reference_integrity,
    validate_segment_range,
)


def _tr(start: float, duration: float, rate: float = 1.0) -> dict:
    return {
        "start_time": {"value": start, "rate": rate},
        "duration": {"value": duration, "rate": rate},
    }


# ---------------------------------------------------------------------------
# OTIO time helpers
# ---------------------------------------------------------------------------


class TestTimeHelpers:
    def test_range_to_ms_half_open(self):
        assert range_to_ms(_tr(1.5, 2.0)) == (1500, 3500)

    def test_rate_scales_value(self):
        # 48 frames at 24fps = 2 seconds.
        assert range_to_ms(_tr(48, 24, rate=24.0)) == (2000, 3000)

    @pytest.mark.parametrize(
        "bad",
        [
            {},
            {"start_time": {"value": 0, "rate": 1}},  # missing duration
            {"start_time": {"value": 0}, "duration": {"value": 1, "rate": 1}},  # no rate
            {"start_time": {"value": 0, "rate": 0}, "duration": {"value": 1, "rate": 1}},
            {"start_time": "0", "duration": {"value": 1, "rate": 1}},
        ],
    )
    def test_malformed_ranges_raise_named_errors(self, bad):
        with pytest.raises(ValueError, match="OTIO TimeRange"):
            validate_segment_range(bad)

    def test_negative_start_rejected(self):
        with pytest.raises(ValueError, match="start_time"):
            validate_segment_range(_tr(-1, 2))

    def test_zero_duration_marker_is_legal(self):
        validate_segment_range(_tr(5, 0))

    def test_start_beyond_asset_duration_rejected(self):
        with pytest.raises(ValueError, match="beyond the asset duration"):
            validate_segment_range(_tr(100, 1), asset_duration_seconds=90)

    def test_end_past_duration_tolerated(self):
        # Producers clamp; probes disagree by frames — only the START is fenced.
        validate_segment_range(_tr(89, 5), asset_duration_seconds=90)

    def test_overlap_is_half_open(self):
        assert segments_overlap(_tr(0, 2), _tr(1, 2)) is True
        assert segments_overlap(_tr(0, 2), _tr(2, 2)) is False  # touching ≠ overlap


# ---------------------------------------------------------------------------
# Deterministic ids
# ---------------------------------------------------------------------------


class TestDeterministicIds:
    def test_same_content_same_id(self):
        payload = {"timerange": _tr(0, 1), "label": "hello"}
        assert deterministic_segment_id("ns", payload) == deterministic_segment_id("ns", payload)

    def test_content_change_changes_id(self):
        a = deterministic_segment_id("ns", {"label": "a"})
        b = deterministic_segment_id("ns", {"label": "b"})
        assert a != b

    def test_the_id_is_NOT_version_scoped(self):
        # The defect this replaces. While the version was in the seed, no id could
        # appear in two versions, so `diff_segment_versions`'s intersection was
        # always empty: `changed` was unreachable and a re-run producing identical
        # output reported every row as removed AND added.
        payload = {"label": "a"}
        assert deterministic_segment_id("ns", payload) == deterministic_segment_id("ns", payload)

    def test_namespace_still_scopes_the_id(self):
        # Two lanes can legitimately hold the same payload; they are not the same
        # row, and collapsing them would merge unrelated lanes.
        payload = {"label": "a"}
        assert deterministic_segment_id("a.b", payload) != deterministic_segment_id("a.c", payload)

    def test_key_order_does_not_matter(self):
        # Canonical JSON — assembly calls building the same item agree.
        a = deterministic_segment_id("ns", {"x": 1, "y": 2})
        b = deterministic_segment_id("ns", {"y": 2, "x": 1})
        assert a == b


# ---------------------------------------------------------------------------
# Row build + projection
# ---------------------------------------------------------------------------


class TestRowBuild:
    def test_build_derives_ms_and_stamps_actor(self):
        row = build_segment_row(
            namespace="audio.transcript",
            version=2,
            payload={"timerange": _tr(1, 2), "label": "line"},
            produced_by={"run_id": "run-1", "execution_id": "exec-1"},
            created_by="run-1",
            created_by_type="workflow",
            now="2026-01-01T00:00:00Z",
        )
        assert row["start_ms"] == 1000
        assert row["end_ms"] == 3000
        assert row["created_by_type"] == "workflow"
        assert row["created_by_run_id"] == "run-1"
        assert row["execution_id"] == "exec-1"
        assert row["version"] == 2

    def test_caller_supplied_id_wins(self):
        row = build_segment_row(
            namespace="ns",
            version=1,
            payload={"timerange": _tr(0, 1)},
            produced_by=None,
            created_by="u1",
            created_by_type="user",
            now="now",
            segment_id="scene-2",
        )
        assert row["segment_id"] == "scene-2"

    def test_projection_hides_internals_and_coerces(self):
        row = build_segment_row(
            namespace="ns",
            version=1,
            payload={"timerange": _tr(0, 1), "label": "x"},
            produced_by=None,
            created_by="key-1",
            created_by_type="api_key",
            now="now",
        )
        row["PK"] = "TENANT#t#ASSET#a"
        row["SK"] = "SEGMENT#..."
        projected = project_segment_row(row)
        assert "PK" not in projected and "SK" not in projected
        assert projected["payload"]["label"] == "x"
        assert projected["createdByType"] == "api_key"
        assert projected["startMs"] == 0

    def test_no_row_carries_a_document_kind_discriminator(self):
        """Every stored row is a source fact, so there is nothing to discriminate.

        Coalescing into search units happens in the INDEXER, derived in memory from
        the whole lane, so no derived row is ever written. A ``documentKind`` field
        here could only ever hold one value — which tells a reader nothing and
        invites a client-side filter that silently passes everything (the marker bar
        had exactly that filter). Asserting its absence keeps it deleted.
        """
        row = build_segment_row(
            namespace="ns",
            version=1,
            payload={"timerange": _tr(0, 1), "label": "x"},
            produced_by=None,
            created_by="u",
            created_by_type="user",
            now="now",
        )
        assert "document_kind" not in row
        assert "documentKind" not in project_segment_row(row)


# ---------------------------------------------------------------------------
# Strict batch validation
# ---------------------------------------------------------------------------


class TestValidateBatchItems:
    def test_normalizes_wire_timerange_into_payload(self):
        items = [{"timeRange": _tr(0, 1), "payload": {"label": "a"}}]
        payloads, failures = validate_batch_items(
            items, asset_duration_seconds=None, validate_payload=lambda p: []
        )
        assert failures == []
        assert payloads[0]["timerange"] == _tr(0, 1)
        assert payloads[0]["label"] == "a"

    def test_every_failure_named_not_just_the_first(self):
        items = [
            {"timeRange": _tr(0, 1), "payload": {"bad": True}},  # schema fail
            {"timeRange": {"start_time": "x"}, "payload": {}},  # range fail
            {"timeRange": _tr(0, 1), "payload": {}},  # fine
        ]

        def validate(payload):
            if payload.get("bad"):
                return [{"field": "bad", "rule": "enum", "message": "not allowed"}]
            return []

        _, failures = validate_batch_items(
            items, asset_duration_seconds=None, validate_payload=validate
        )
        assert len(failures) == 2
        assert {f["index"] for f in failures} == {0, 1}
        assert failures[0]["rule"] == "enum"
        assert failures[1]["rule"] == "timerange"

    def test_failures_carry_the_caller_id_when_present(self):
        items = [{"id": "scene-9", "timeRange": {}, "payload": {}}]
        _, failures = validate_batch_items(
            items, asset_duration_seconds=None, validate_payload=lambda p: []
        )
        assert failures[0]["id"] == "scene-9"

    def test_duration_fence_applies(self):
        items = [{"timeRange": _tr(500, 1), "payload": {}}]
        _, failures = validate_batch_items(
            items, asset_duration_seconds=60, validate_payload=lambda p: []
        )
        assert failures and "beyond the asset duration" in failures[0]["message"]


# ---------------------------------------------------------------------------
# Group fallback + alias map
# ---------------------------------------------------------------------------


class TestGrouping:
    def test_derive_group_is_the_dotted_prefix(self):
        assert derive_group("audio.transcript") == "audio"
        assert derive_group("audio.music.lyrics") == "audio"
        assert derive_group("flat") == "flat"

    def test_group_alias_map_shapes_and_sorts(self):
        rows = [
            {
                "namespace": "structure.shots",
                "production": 2,
                "latest": 3,
                "candidate": 3,
                "production_count": 40,
                "updated_at": "t",
            },
            {
                "namespace": "audio.transcript",
                "production": 1,
                "latest": 1,
                "production_count": 120,
            },
        ]
        groups = group_alias_map(rows)
        assert [g["namespace"] for g in groups] == ["audio.transcript", "structure.shots"]
        assert groups[0]["group"] == "audio"
        assert groups[1]["candidate"] == 3
        assert groups[1]["productionCount"] == 40


# ---------------------------------------------------------------------------
# Version diff
# ---------------------------------------------------------------------------


class TestDiff:
    def test_the_diff_reports_no_derived_chunk_counts(self):
        """The partition this once carried discriminated on the assets-plane
        ``document_kind``, deleted when coalescing moved to the indexer.
        Every stored row is a source fact now, so the predicate always passed and
        ``chunks`` was three zeroes on every call — telling a caller re-chunking did
        not happen, when the truth is the question can no longer be asked."""
        rows = [{"segment_id": "a", "payload": {"x": 1}}]
        assert "chunks" not in diff_segment_versions(rows, rows)

    def test_added_removed_changed(self):
        v1 = [
            {"segment_id": "a", "payload": {"label": "one"}},
            {"segment_id": "b", "payload": {"label": "two"}},
        ]
        v2 = [
            {"segment_id": "b", "payload": {"label": "two-edited"}},
            {"segment_id": "c", "payload": {"label": "three"}},
        ]
        diff = diff_segment_versions(v1, v2)
        assert diff == {
            "added": ["c"],
            "removed": ["a"],
            "changed": ["b"],
        }

    def test_identical_versions_diff_empty(self):
        rows = [{"segment_id": "a", "payload": {"x": 1}}]
        assert diff_segment_versions(rows, rows) == {
            "added": [],
            "removed": [],
            "changed": [],
        }


class TestDiffAcrossRealVersions:
    """The diff against ids the write path actually mints.

    The tests above hand-write ids, so they pass whatever the id function does —
    which is exactly why the version-scoping defect survived. These build rows the
    way the write path does, at two different versions, so the diff is exercised
    end to end.
    """

    def _row(self, payload, *, version, segment_id=None):
        return build_segment_row(
            namespace="audio.transcript",
            version=version,
            payload=payload,
            produced_by=None,
            created_by="u1",
            created_by_type="user",
            now="2026-01-01T00:00:00Z",
            segment_id=segment_id,
        )

    def test_a_rerun_producing_identical_output_diffs_to_nothing(self):
        # The defect: this used to report every row as removed AND added. On a
        # 3000-cue transcript, 6000 entries describing a no-op.
        payloads = [
            {"timerange": _tr(0, 1), "label": "one"},
            {"timerange": _tr(1, 1), "label": "two"},
        ]
        v1 = [self._row(p, version=1) for p in payloads]
        v2 = [self._row(p, version=2) for p in payloads]
        assert diff_segment_versions(v1, v2) == {
            "added": [],
            "removed": [],
            "changed": [],
        }

    def test_an_inserted_row_is_reported_once(self):
        base = {"timerange": _tr(0, 1), "label": "one"}
        extra = {"timerange": _tr(1, 1), "label": "two"}
        v1 = [self._row(base, version=1)]
        v2 = [self._row(base, version=2), self._row(extra, version=2)]
        diff = diff_segment_versions(v1, v2)
        assert diff["removed"] == []
        assert diff["changed"] == []
        assert diff["added"] == [deterministic_segment_id("audio.transcript", extra)]

    def test_a_deleted_row_is_reported_once(self):
        base = {"timerange": _tr(0, 1), "label": "one"}
        gone = {"timerange": _tr(1, 1), "label": "two"}
        v1 = [self._row(base, version=1), self._row(gone, version=1)]
        v2 = [self._row(base, version=2)]
        diff = diff_segment_versions(v1, v2)
        assert diff["added"] == []
        assert diff["removed"] == [deterministic_segment_id("audio.transcript", gone)]

    def test_a_machine_rewrite_surfaces_as_one_removal_plus_one_addition(self):
        # Honest: a pipeline re-run has no way to know its new cue is "the same"
        # cue, so nothing carried identity and the diff must not claim otherwise.
        v1 = [self._row({"timerange": _tr(0, 1), "label": "one"}, version=1)]
        v2 = [self._row({"timerange": _tr(0, 1), "label": "one corrected"}, version=2)]
        diff = diff_segment_versions(v1, v2)
        assert len(diff["added"]) == 1
        assert len(diff["removed"]) == 1
        assert diff["changed"] == []

    def test_carried_identity_makes_a_content_change_report_as_CHANGED(self):
        # The segment edit path, and the case that was previously unreachable: an
        # editor knows which row it is editing, so it passes the existing id and
        # identity survives the content change.
        original = {"timerange": _tr(0, 1), "label": "one"}
        v1 = [self._row(original, version=1)]
        carried = v1[0]["segment_id"]
        v2 = [
            self._row(
                {"timerange": _tr(0, 1), "label": "one corrected"},
                version=2,
                segment_id=carried,
            )
        ]
        assert diff_segment_versions(v1, v2) == {
            "added": [],
            "removed": [],
            "changed": [carried],
        }

    def test_a_carried_row_with_unchanged_content_is_not_reported(self):
        original = {"timerange": _tr(0, 1), "label": "one"}
        v1 = [self._row(original, version=1)]
        v2 = [self._row(original, version=2, segment_id=v1[0]["segment_id"])]
        assert diff_segment_versions(v1, v2) == {
            "added": [],
            "removed": [],
            "changed": [],
        }

    def test_a_moved_boundary_with_carried_identity_is_a_change(self):
        # The time range lives in the payload, so a moved boundary is a change
        # like any other rather than a separate axis.
        v1 = [self._row({"timerange": _tr(0, 1), "label": "one"}, version=1)]
        carried = v1[0]["segment_id"]
        v2 = [self._row({"timerange": _tr(0, 2), "label": "one"}, version=2, segment_id=carried)]
        assert diff_segment_versions(v1, v2)["changed"] == [carried]

    def test_legacy_version_scoped_ids_degrade_to_total_churn(self):
        # Rows written before the change keep their old ids (they are immutable, and
        # re-deriving would move their sort keys), so a diff spanning the boundary
        # still reports churn. Documented, and no worse than the old behaviour.
        payload = {"timerange": _tr(0, 1), "label": "one"}
        legacy = dict(self._row(payload, version=1), segment_id="legacy-version-scoped-id")
        current = self._row(payload, version=2)
        diff = diff_segment_versions([legacy], [current])
        assert diff["changed"] == []
        assert len(diff["added"]) == 1
        assert len(diff["removed"]) == 1


class TestReferenceIntegrity:
    """the two runtime reference forms, validated at write time."""

    def _check(self, payloads, *, batch_ids=frozenset(), staged_ids=frozenset(), existing=()):
        existing_set = set(existing)
        return validate_reference_integrity(
            payloads,
            namespace="structure.shots",
            reference_fields=["parentId"],
            batch_ids=set(batch_ids),
            staged_ids=set(staged_ids),
            version_exists=lambda ns, v: (ns, v) in existing_set,
        )

    def test_sibling_ref_to_a_batch_id_validates(self):
        failures = self._check([{"parentId": {"segmentId": "scene-1"}}], batch_ids={"scene-1"})
        assert failures == []

    def test_sibling_ref_to_a_staged_id_validates(self):
        failures = self._check([{"parentId": {"segmentId": "scene-1"}}], staged_ids={"scene-1"})
        assert failures == []

    def test_sibling_ref_to_an_absent_id_fails_naming_the_target(self):
        failures = self._check([{"parentId": {"segmentId": "ghost"}}])
        assert len(failures) == 1
        assert failures[0]["rule"] == "reference_integrity"
        assert "ghost" in failures[0]["message"]

    def test_unpinned_cross_namespace_ref_fails(self):
        failures = self._check([{"parentId": {"namespace": "audio.transcript"}}])
        assert failures[0]["rule"] == "reference_unpinned"

    def test_pinned_ref_to_an_existing_version_validates(self):
        failures = self._check(
            [{"parentId": {"namespace": "audio.transcript", "version": 2}}],
            existing={("audio.transcript", 2)},
        )
        assert failures == []

    def test_pinned_ref_to_a_nonexistent_version_fails(self):
        failures = self._check([{"parentId": {"namespace": "audio.transcript", "version": 9}}])
        assert failures[0]["rule"] == "reference_integrity"
        assert "version 9" in failures[0]["message"]

    def test_self_namespace_pin_is_rejected(self):
        """Within the lane, the sibling form carries the integrity."""
        failures = self._check(
            [{"parentId": {"namespace": "structure.shots", "version": 1}}],
            existing={("structure.shots", 1)},
        )
        assert failures[0]["rule"] == "reference_integrity"

    def test_schema_level_pointer_passes_through(self):
        """{targetSchema, targetField} carries no runtime target."""
        failures = self._check([{"parentId": {"targetSchema": "sch-1", "targetField": "name"}}])
        assert failures == []

    def test_non_dict_and_absent_values_pass_through(self):
        """Shape enforcement belongs to the compiled schema's oneOf."""
        failures = self._check([{"parentId": "not-a-dict"}, {"label": "no ref"}])
        assert failures == []

    def test_no_reference_fields_short_circuits(self):
        assert (
            validate_reference_integrity(
                [{"parentId": {"segmentId": "ghost"}}],
                namespace="ns",
                reference_fields=[],
                batch_ids=set(),
                staged_ids=set(),
                version_exists=lambda ns, v: False,
            )
            == []
        )


class TestSegmentProvenance:
    """One provenance stamp per VERSION; rows reference the version and copy nothing."""

    _STAMP = {
        "contractVersion": 1,
        "origin": "pipeline",
        "actor": {"kind": "pipeline", "id": "pipe-1"},
        "writerRun": {
            "executionId": "exec-1",
            "nodeRunId": "run-1",
            "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "News", "version": 2},
            "node": {
                "kind": "node",
                "id": "update-asset-metadata",
                "nameAtWrite": "update-asset-metadata",
            },
        },
        "producerLabel": "pegasus",
        "contributions": [
            {
                "role": "segmentation",
                "invocationId": "inv-1",
                "assurance": "asserted",
                "model": {
                    "kind": "model",
                    "id": "m",
                    "coordinate": "twelvelabs/pegasus1.5",
                    "nameAtWrite": "Pegasus 1.5",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3",
                    "version": 4,
                    "nameAtWrite": "News Segment Metadata",
                },
            },
            {
                "role": "on-screen-text",
                "invocationId": "inv-2",
                "assurance": "asserted",
                "model": {
                    "kind": "model",
                    "id": "c",
                    "coordinate": "bedrock/claude",
                    "nameAtWrite": "Claude",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3LT",
                    "version": 1,
                    "nameAtWrite": "Lower Third",
                },
            },
        ],
        "derivedFrom": [],
        "writtenAt": "2026-10-02T21:20:30.000Z",
    }

    def _row(self, produced_by):
        return build_segment_row(
            namespace="editorial.stories",
            version=1,
            payload={"timerange": _tr(0, 5), "label": "story"},
            produced_by=produced_by,
            created_by="run-1",
            created_by_type="workflow",
            now="now",
        )

    def test_a_row_references_its_run_and_version_and_copies_no_stamp(self):
        row = self._row({"run_id": "run-1", "execution_id": "exec-1", "generated_by": {"x": 1}})
        assert row["created_by_run_id"] == "run-1" and row["execution_id"] == "exec-1"
        assert "generated_by" not in row and "model_id" not in row and "provenance" not in row
        projected = project_segment_row(row)
        assert projected["createdByRunId"] == "run-1" and projected["executionId"] == "exec-1"
        assert "generatedBy" not in projected and "modelId" not in projected

    def test_version_meta_projects_the_stamp_and_its_summaries(self):
        from domain.segment_service import project_version_meta

        meta = project_version_meta({"version": 2, "provenance": self._STAMP, "execution_id": "e"})
        assert meta["provenance"]["origin"] == "pipeline"
        assert meta["producerLabel"] == "pegasus"
        assert (meta["promptId"], meta["promptVersion"], meta["promptName"]) == (
            "01M3",
            4,
            "News Segment Metadata",
        )
        assert meta["promptCount"] == 2
        assert meta["modelId"] == "twelvelabs/pegasus1.5"
        assert (meta["pipelineId"], meta["pipelineName"]) == ("pipe-1", "News")
        assert meta["executionId"] == "e"

    def test_version_meta_without_a_stamp_projects_nulls(self):
        from domain.segment_service import project_version_meta

        meta = project_version_meta({"version": 1})
        assert meta["provenance"] is None
        assert meta["promptId"] is None and meta["modelId"] is None and meta["promptCount"] == 0


class TestResolveAssetDuration:
    """Same lookup order as the node SDK's AssetAccessor.get_duration_seconds."""

    def test_namespaced_mirror_key(self):
        from domain.segment_service import resolve_asset_duration_seconds

        assert (
            resolve_asset_duration_seconds(
                {"metadata": {"technical.general": {"duration_seconds": "12.5"}}}
            )
            == 12.5
        )

    def test_legacy_nested_key(self):
        from domain.segment_service import resolve_asset_duration_seconds

        assert (
            resolve_asset_duration_seconds(
                {"metadata": {"technical": {"general": {"duration_seconds": 9}}}}
            )
            == 9.0
        )

    def test_an_asset_whose_global_values_are_a_view_answers_from_its_source_file(self):
        """The source file's named values (``technical.general.duration``) are a view of its tag
        rows, so the asset's own metadata mirror holds no ``technical`` key. The bound then
        comes from the representations, source file first, exactly as the SDK answers."""
        from domain.segment_service import resolve_asset_duration_seconds

        core = {"metadata": {"descriptive.base": {"tags": ["a"]}}}
        reps = [
            {"purposes": ["proxy/viewing"], "technical": {"durationSeconds": 60.5}},
            {"purposes": ["source/original"], "technical": {"general": {"durationSeconds": 60}}},
        ]
        assert resolve_asset_duration_seconds(core, reps) == 60.0

    def test_source_original_wins_over_proxy(self):
        from domain.segment_service import resolve_asset_duration_seconds

        reps = [
            {"purposes": ["proxy/viewing"], "technical": {"durationSeconds": "60.04"}},
            {"purposes": ["source/original"], "technical": {"video": [{"durationSeconds": 60}]}},
        ]
        assert resolve_asset_duration_seconds({"metadata": {}}, reps) == 60.0

    def test_namespace_wins_over_representations(self):
        from domain.segment_service import resolve_asset_duration_seconds

        core = {"metadata": {"technical.general": {"durationSeconds": 30}}}
        assert (
            resolve_asset_duration_seconds(
                core, [{"purposes": ["source/original"], "technical": {"durationSeconds": 60}}]
            )
            == 30.0
        )

    def test_a_decode_well_past_a_short_header_wins(self):
        """A test programme: header 1960.607 s, every decode about 2562 s."""
        from domain.segment_service import resolve_asset_duration_seconds

        reps = [
            {
                "purposes": ["source/original"],
                "technical": {"general": {"durationSeconds": 1960.607}},
            },
            {"purposes": ["proxy/viewing"], "technical": {"durationSeconds": 2562.02}},
            {"purposes": ["analysis/audio"], "technical": {"duration_seconds": 1960.61}},
            {"purposes": ["text/transcript"], "technical": {"durationSeconds": 2561.985}},
        ]
        assert resolve_asset_duration_seconds({"metadata": {}}, reps) == 2562.02

    def test_a_decode_past_the_namespace_header_wins(self):
        from domain.segment_service import resolve_asset_duration_seconds

        core = {"metadata": {"technical.general": {"durationSeconds": 30}}}
        reps = [{"purposes": ["proxy/viewing"], "technical": {"durationSeconds": 60}}]
        assert resolve_asset_duration_seconds(core, reps) == 60.0

    def test_unknown_or_invalid_is_none(self):
        from domain.segment_service import resolve_asset_duration_seconds

        assert resolve_asset_duration_seconds({}) is None
        assert (
            resolve_asset_duration_seconds(
                {"metadata": {"technical.general": {"duration_seconds": "x"}}},
                [{"technical": {"durationSeconds": 0}}],
            )
            is None
        )
