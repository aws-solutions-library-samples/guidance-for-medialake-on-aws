"""Trigger worker — subjects as platform refs.

Three behaviours the plan adds to the one place that sees a run start:

* a domain event is adapted into Ref-shaped subjects (asset or entity, never both);
* every asset-bearing subject gets its lane production versions pinned under
  ``metadata.versions`` so a node can read exactly what the run started from;
* a trigger that opted in (``TRIGGER_SUBJECT_EXPANSION=segment_rows``) fans a segment
  alias move out into one execution per row, with a cap that refuses rather than storms.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from pipelines.workers.trigger import handler as worker
from pipelines.workers.trigger.handler import (
    _expand_segment_rows,
    _FanOutRefused,
    _refs_from_domain_event,
    _snapshot_subject_versions,
    _synthesize_service_event_envelope,
)
from shared_utilities.refs import ref_key
from shared_utilities.trigger_envelope import (
    OriginKind,
    build_envelope,
    parse_envelope,
    subject_segment_refs,
)

ASSET = "01a0740b905d_205c7db8dc79"


# ---------------------------------------------------------------------------
# Domain-event adaptation emits refs
# ---------------------------------------------------------------------------


class TestRefsFromDomainEvent:
    def test_an_asset_event_yields_asset_refs(self):
        assert _refs_from_domain_event({"asset_id": ASSET}) == [{"kind": "asset", "assetId": ASSET}]
        assert _refs_from_domain_event({"asset_ids": ["a", "b"]}) == [
            {"kind": "asset", "assetId": "a"},
            {"kind": "asset", "assetId": "b"},
        ]

    def test_an_entity_event_yields_entity_refs(self):
        assert _refs_from_domain_event({"entity_id": "e-1"}) == [
            {"kind": "entity", "entityId": "e-1"}
        ]

    def test_an_event_naming_both_is_read_as_the_asset(self):
        """One event, one kind: the flat single-subject alias every consumer reads is the
        asset, so an event that happens to carry both is never two kinds of run."""
        refs = _refs_from_domain_event({"asset_id": ASSET, "entity_id": "e-1"})
        assert refs == [{"kind": "asset", "assetId": ASSET}]

    def test_an_event_naming_nothing_yields_no_envelope(self):
        assert _refs_from_domain_event({"representation_id": "rep"}) == []
        assert (
            _synthesize_service_event_envelope(
                {"source": "x", "detail-type": "Y", "detail": {"representation_id": "rep"}}
            )
            is None
        )

    def test_a_whole_ref_wins_over_the_flat_id(self, monkeypatch):
        """Collections publish the exact item (``ref``) beside the owning ``asset_id``."""
        segment = {
            "kind": "asset_segment",
            "assetId": ASSET,
            "extent": {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": 0, "rate": 1000},
                    "duration": {"value": 5000, "rate": 1000},
                },
            },
        }
        # A pipeline that accepts segments runs ON the segment.
        monkeypatch.setattr(worker, "TRIGGER_SUBJECT_KINDS", frozenset({"asset", "asset_segment"}))
        assert _refs_from_domain_event({"asset_id": ASSET, "ref": segment}) == [segment]
        # One that does not runs on the owning asset, as every earlier deploy did.
        monkeypatch.setattr(worker, "TRIGGER_SUBJECT_KINDS", frozenset({"asset"}))
        assert _refs_from_domain_event({"asset_id": ASSET, "ref": segment}) == [
            {"kind": "asset", "assetId": ASSET}
        ]
        # A deploy before the env existed: whole assets only.
        monkeypatch.setattr(worker, "TRIGGER_SUBJECT_KINDS", frozenset())
        assert _refs_from_domain_event({"asset_id": ASSET, "ref": segment}) == [
            {"kind": "asset", "assetId": ASSET}
        ]
        # A whole-asset ref is itself.
        assert _refs_from_domain_event(
            {"asset_id": ASSET, "ref": {"kind": "asset", "assetId": ASSET}}
        ) == [{"kind": "asset", "assetId": ASSET}]

    def test_a_malformed_ref_falls_back_to_the_flat_keys(self):
        assert _refs_from_domain_event({"asset_id": ASSET, "ref": {"kind": "nope"}}) == [
            {"kind": "asset", "assetId": ASSET}
        ]
        assert _refs_from_domain_event({"asset_id": ASSET, "ref": "x"}) == [
            {"kind": "asset", "assetId": ASSET}
        ]

    def test_a_segment_ref_makes_a_segment_subject_envelope(self, monkeypatch):
        monkeypatch.setattr(worker, "TRIGGER_SUBJECT_KINDS", frozenset({"asset", "asset_segment"}))
        fixture_ref = {
            "kind": "asset_segment",
            "assetId": ASSET,
            "extent": {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": 0, "rate": 1000},
                    "duration": {"value": 5000, "rate": 1000},
                },
            },
        }
        envelope = _synthesize_service_event_envelope(
            {
                "source": "media-lake.collections",
                "detail-type": "CollectionItemAdded",
                "detail": {
                    "collection_id": "c-1",
                    "asset_id": ASSET,
                    "ref": fixture_ref,
                    "ref_key": "k",
                },
            }
        )
        assert envelope is not None
        parse_envelope(envelope)
        assert len(subject_segment_refs(envelope)) == 1
        assert envelope["subjects"][0]["kind"] == "asset_segment"
        assert envelope["subject"]["assetId"] == ASSET

    def test_the_synthesized_envelope_parses_and_names_its_origin(self):
        envelope = _synthesize_service_event_envelope(
            {
                "source": "media-lake.entities",
                "detail-type": "EntityCreated",
                "detail": {"entity_id": "e-1"},
            }
        )
        assert envelope is not None
        assert parse_envelope(envelope) is envelope
        assert envelope["subject"] == {"kind": "entity", "entityId": "e-1"}
        assert envelope["origin"] == {
            "kind": "service-event",
            "triggeredBy": "media-lake.entities/EntityCreated",
        }


# ---------------------------------------------------------------------------
# Lane-version snapshot
# ---------------------------------------------------------------------------


def _groups(**versions: int | None) -> list[dict[str, Any]]:
    return [{"namespace": ns, "production": v, "candidate": None} for ns, v in versions.items()]


class TestSnapshotSubjectVersions:
    def test_every_asset_bearing_subject_gets_its_lanes_pinned(self):
        subjects = [
            {"kind": "asset", "assetId": "a-1"},
            {
                "kind": "asset_segment",
                "assetId": "a-1",
                "extent": {"kind": "time_point", "time": {"value": 1, "rate": 1}},
            },
            {"kind": "entity", "entityId": "e-1"},
        ]
        with patch.object(
            worker, "_read_segment_groups", return_value=_groups(transcript=3, shots=7, empty=None)
        ) as read:
            _snapshot_subject_versions("t", subjects)
        assert read.call_count == 1, "one read per asset, not per subject"
        assert subjects[0]["metadata"] == {"versions": {"transcript": 3, "shots": 7}}
        assert subjects[1]["metadata"] == {"versions": {"transcript": 3, "shots": 7}}
        assert "metadata" not in subjects[2], "an entity has no lanes"

    def test_an_author_pinned_version_is_kept(self):
        subjects = [
            {"kind": "asset", "assetId": "a-1", "metadata": {"versions": {"transcript": 1}}}
        ]
        with patch.object(
            worker, "_read_segment_groups", return_value=_groups(transcript=3, shots=7)
        ):
            _snapshot_subject_versions("t", subjects)
        assert subjects[0]["metadata"]["versions"] == {"transcript": 1, "shots": 7}

    def test_a_failed_read_leaves_the_subject_unpinned_and_the_run_alive(self):
        subjects = [{"kind": "asset", "assetId": "a-1"}]
        with patch.object(worker, "_read_segment_groups", side_effect=RuntimeError("down")):
            _snapshot_subject_versions("t", subjects)
        assert subjects == [{"kind": "asset", "assetId": "a-1"}]


# ---------------------------------------------------------------------------
# Opt-in row fan-out
# ---------------------------------------------------------------------------


def _alias_event(*, envelope: dict | None = None, grain: str = "segment") -> dict[str, Any]:
    detail: dict[str, Any] = {
        "tenant_id": "t",
        "scope": "asset",
        "grain": grain,
        "resource_id": "transcript",
        "asset_id": ASSET,
        "namespace": "transcript",
        "alias": "production",
        "action": "promoted",
        "from_version": None,
        "to_version": 4,
        # Every published event carries one (shared_utilities.events stamps it), and
        # every row event the fan-out re-enters inherits it.
        "event_id": "evt-alias-1",
    }
    if envelope is not None:
        detail["envelope"] = envelope
    return {"source": "media-lake.assets", "detail-type": "MetadataAliasUpdated", "detail": detail}


def _rows(n: int) -> list[dict[str, Any]]:
    return [
        {
            "id": f"row-{i}",
            "timeRange": {
                "start_time": {"value": i * 1000, "rate": 1000},
                "duration": {"value": 500, "rate": 1000},
            },
            "startMs": i * 1000,
            "endMs": i * 1000 + 500,
            "payload": {"text": f"row {i}"},
        }
        for i in range(n)
    ]


class TestExpandSegmentRows:
    def test_not_opted_in_means_no_expansion(self):
        with patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", ""):
            assert _expand_segment_rows(_alias_event(), tenant_id="t") is None

    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    def test_only_a_segment_grain_alias_move_expands(self):
        with patch.object(worker, "_read_segment_rows") as read:
            assert _expand_segment_rows(_alias_event(grain="whole"), tenant_id="t") is None
            other = {"source": "s", "detail-type": "AssetCreated", "detail": {"asset_id": ASSET}}
            assert _expand_segment_rows(other, tenant_id="t") is None
        read.assert_not_called()

    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    def test_one_asset_segment_subject_per_row_with_provenance_and_pins(self):
        with (
            patch.object(worker, "_read_segment_rows", return_value=(_rows(3), False)) as read,
            patch.object(
                worker, "_read_segment_groups", return_value=_groups(transcript=4, shots=2)
            ),
        ):
            subjects = _expand_segment_rows(_alias_event(), tenant_id="t")
        read.assert_called_once_with(
            "t", ASSET, "transcript", 4, limit=worker.MAX_SEGMENT_ROW_FANOUT
        )
        assert subjects is not None and len(subjects) == 3
        first = subjects[0]
        assert first["kind"] == "asset_segment"
        assert first["assetId"] == ASSET
        assert first["extent"] == {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 0, "rate": 1000},
                "duration": {"value": 500, "rate": 1000},
            },
        }
        assert first["provenance"] == [{"namespace": "transcript", "version": 4, "rowId": "row-0"}]
        assert first["metadata"] == {"versions": {"transcript": 4, "shots": 2}}
        # Each subject is a valid envelope subject with a distinct canonical key.
        envelopes = [
            build_envelope(origin=OriginKind.SERVICE_EVENT, subjects=[s]) for s in subjects
        ]
        keys = {ref_key(subject_segment_refs(parse_envelope(e))[0]) for e in envelopes}
        assert len(keys) == 3

    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    def test_the_announced_lane_is_pinned_at_the_announced_version_even_if_the_alias_moved_on(
        self,
    ):
        with (
            patch.object(worker, "_read_segment_rows", return_value=(_rows(1), False)),
            patch.object(worker, "_read_segment_groups", return_value=_groups(transcript=9)),
        ):
            [subject] = _expand_segment_rows(_alias_event(), tenant_id="t") or []
        assert subject["metadata"]["versions"]["transcript"] == 4

    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    @patch.object(worker, "MAX_SEGMENT_ROW_FANOUT", 2)
    def test_beyond_the_cap_is_refused_not_started(self):
        with (
            patch.object(worker, "_read_segment_rows", return_value=(_rows(3), True)),
            pytest.raises(_FanOutRefused),
        ):
            _expand_segment_rows(_alias_event(), tenant_id="t")


class TestProcessRecordFanOut:
    """The worker starts N executions for N rows, each on its own asset-segment subject."""

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch.object(worker, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:test")
    @patch.object(worker, "PIPELINE_ID", "pipe-abc")
    @patch.object(worker, "TENANT_ID", "tenant-xyz")
    @patch.object(worker, "DATA_BUCKET", "pipeline-data")
    @patch.object(worker, "ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch.object(worker, "MAX_CONCURRENT_EXECUTIONS", 40)
    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    def test_each_row_becomes_its_own_execution(self, mock_get_sfn, mock_get_s3):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_get_sfn.return_value = sfn
        mock_get_s3.return_value = MagicMock()

        with (
            patch.object(worker, "_read_segment_rows", return_value=(_rows(2), False)),
            patch.object(worker, "_read_segment_groups", return_value=_groups(transcript=4)),
        ):
            worker._process_record({"body": json.dumps(_alias_event()), "messageId": "m"})

        assert sfn.start_execution.call_count == 2
        names = {call[1]["name"] for call in sfn.start_execution.call_args_list}
        assert len(names) == 2, "one deterministic name per row"
        inputs = [json.loads(call[1]["input"]) for call in sfn.start_execution.call_args_list]
        subjects = [i["context"]["input_subjects"] for i in inputs]
        assert all(len(s) == 1 and s[0]["kind"] == "asset_segment" for s in subjects)
        assert {s[0]["provenance"][0]["rowId"] for s in subjects} == {"row-0", "row-1"}

        # A redelivery of the same alias event mints the same per-row names, so
        # StartExecution refuses the duplicates instead of starting the rows twice.
        sfn.start_execution.reset_mock()
        with (
            patch.object(worker, "_read_segment_rows", return_value=(_rows(2), False)),
            patch.object(worker, "_read_segment_groups", return_value=_groups(transcript=4)),
        ):
            worker._process_record({"body": json.dumps(_alias_event()), "messageId": "m2"})
        assert {call[1]["name"] for call in sfn.start_execution.call_args_list} == names

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch.object(worker, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:test")
    @patch.object(worker, "PIPELINE_ID", "pipe-abc")
    @patch.object(worker, "TENANT_ID", "tenant-xyz")
    @patch.object(worker, "DATA_BUCKET", "pipeline-data")
    @patch.object(worker, "ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch.object(worker, "MAX_CONCURRENT_EXECUTIONS", 40)
    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    def test_rows_that_share_an_extent_each_get_their_own_execution(
        self, mock_get_sfn, mock_get_s3
    ):
        # Two labels over one shot: same timeRange, different row ids.
        (row,) = _rows(1)
        rows = [dict(row, id="row-a"), dict(row, id="row-b", payload={"text": "b"})]
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_get_sfn.return_value = sfn
        mock_get_s3.return_value = MagicMock()

        def run(message_id: str) -> set[str]:
            sfn.start_execution.reset_mock()
            with (
                patch.object(worker, "_read_segment_rows", return_value=(rows, False)),
                patch.object(worker, "_read_segment_groups", return_value=_groups(transcript=4)),
            ):
                worker._process_record(
                    {"body": json.dumps(_alias_event()), "messageId": message_id}
                )
            return {call[1]["name"] for call in sfn.start_execution.call_args_list}

        names = run("m")
        assert sfn.start_execution.call_count == 2
        assert len(names) == 2, "rows over the same extent are told apart by row id"
        assert run("m2") == names, "redelivery mints the same per-row names"

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch.object(worker, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:test")
    @patch.object(worker, "PIPELINE_ID", "pipe-abc")
    @patch.object(worker, "TENANT_ID", "tenant-xyz")
    @patch.object(worker, "DATA_BUCKET", "pipeline-data")
    @patch.object(worker, "ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch.object(worker, "MAX_CONCURRENT_EXECUTIONS", 40)
    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    def test_an_alias_event_that_arrived_with_an_envelope_is_one_start(
        self, mock_get_sfn, mock_get_s3
    ):
        """A replayed row event (or any producer-enveloped alias event) is never expanded
        again — otherwise a redelivery would square the fan-out."""
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_get_sfn.return_value = sfn
        mock_get_s3.return_value = MagicMock()
        envelope = build_envelope(origin=OriginKind.SERVICE_EVENT, subject_asset_ids=[ASSET])
        with patch.object(worker, "_read_segment_rows") as read:
            worker._process_record(
                {"body": json.dumps(_alias_event(envelope=envelope)), "messageId": "m"}
            )
        read.assert_not_called()
        assert sfn.start_execution.call_count == 1

    @patch("pipelines.workers.trigger.handler._get_s3_client")
    @patch("pipelines.workers.trigger.handler._get_sfn_client")
    @patch("pipelines.workers.trigger.handler._publish_trigger_rejected")
    @patch.object(worker, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123:stateMachine:test")
    @patch.object(worker, "PIPELINE_ID", "pipe-abc")
    @patch.object(worker, "TENANT_ID", "tenant-xyz")
    @patch.object(worker, "DATA_BUCKET", "pipeline-data")
    @patch.object(worker, "ENTRY_INSTANCE_IDS", ["n_00001"])
    @patch.object(worker, "TRIGGER_SUBJECT_EXPANSION", "segment_rows")
    @patch.object(worker, "MAX_SEGMENT_ROW_FANOUT", 1)
    def test_over_the_cap_publishes_trigger_rejected_and_starts_nothing(
        self, rejected, mock_get_sfn, mock_get_s3
    ):
        sfn = MagicMock()
        mock_get_sfn.return_value = sfn
        mock_get_s3.return_value = MagicMock()
        with patch.object(worker, "_read_segment_rows", return_value=(_rows(2), True)):
            worker._process_record({"body": json.dumps(_alias_event()), "messageId": "m"})
        sfn.start_execution.assert_not_called()
        rejected.assert_called_once()
        assert rejected.call_args[0][1] == "segment_row_fanout_exceeded"


# ---------------------------------------------------------------------------
# A Re-run reproduces the lanes its original run read
# ---------------------------------------------------------------------------


class TestReplaySubjectVersions:
    """A Re-run replays the original trigger, so it must also replay the lane versions
    the original was pinned to — not whatever is production now — and must not read the
    lane alias map to do it."""

    _SEGMENT = {
        "kind": "asset_segment",
        "assetId": "a-1",
        "extent": {"kind": "time_point", "time": {"value": 1, "rate": 1}},
    }

    def test_the_originals_pins_are_copied_onto_matching_subjects(self):
        from decimal import Decimal

        original = [
            {
                "kind": "asset",
                "assetId": "a-1",
                "metadata": {"versions": {"transcript": Decimal(2)}},
            },
            {**self._SEGMENT, "metadata": {"versions": {"shots": Decimal(5)}}},
        ]
        subjects = [{"kind": "asset", "assetId": "a-1"}, dict(self._SEGMENT)]
        with (
            patch.object(worker, "_original_input_subjects", return_value=original) as read,
            patch.object(worker, "_read_segment_groups") as groups,
        ):
            worker._replay_subject_versions("t", subjects, original_execution_id="exec-1")
        read.assert_called_once_with("t", "exec-1")
        groups.assert_not_called()
        assert subjects[0]["metadata"] == {"versions": {"transcript": 2}}
        assert subjects[1]["metadata"] == {"versions": {"shots": 5}}

    def test_an_original_without_pins_leaves_the_rerun_reading_through_the_alias(self):
        subjects = [{"kind": "asset", "assetId": "a-1"}]
        with (
            patch.object(
                worker,
                "_original_input_subjects",
                return_value=[{"kind": "asset", "assetId": "a-1"}],
            ),
            patch.object(worker, "_read_segment_groups") as groups,
        ):
            worker._replay_subject_versions("t", subjects, original_execution_id="exec-1")
        groups.assert_not_called()
        assert subjects == [{"kind": "asset", "assetId": "a-1"}]

    def test_an_author_pin_on_the_rerun_is_kept(self):
        subjects = [
            {"kind": "asset", "assetId": "a-1", "metadata": {"versions": {"transcript": 9}}}
        ]
        original = [
            {"kind": "asset", "assetId": "a-1", "metadata": {"versions": {"transcript": 2}}}
        ]
        with patch.object(worker, "_original_input_subjects", return_value=original):
            worker._replay_subject_versions("t", subjects, original_execution_id="exec-1")
        assert subjects[0]["metadata"]["versions"] == {"transcript": 9}

    def test_a_rerun_reads_the_representation_version_the_original_ran_on(self):
        """A newer version landing since must not
        change what a Re-run reads."""
        original = [
            {
                "kind": "asset",
                "assetId": "a-1",
                "metadata": {"representation": {"representationId": "rep-1", "versionId": "ver-2"}},
            }
        ]
        subjects = [{"kind": "asset", "assetId": "a-1"}]
        with patch.object(worker, "_original_input_subjects", return_value=original):
            worker._replay_subject_versions("t", subjects, original_execution_id="exec-1")
        assert subjects[0]["metadata"] == {
            "representation": {"representationId": "rep-1", "versionId": "ver-2"}
        }

    def test_the_snapshot_keeps_the_producers_representation_pin(self):
        subjects = [
            {
                "kind": "asset",
                "assetId": "a-1",
                "metadata": {"representation": {"representationId": "rep-1", "versionId": "ver-3"}},
            }
        ]
        with patch.object(
            worker,
            "_read_segment_groups",
            return_value=[{"namespace": "transcript", "production": 4}],
        ):
            worker._snapshot_subject_versions("t", subjects)
        assert subjects[0]["metadata"] == {
            "representation": {"representationId": "rep-1", "versionId": "ver-3"},
            "versions": {"transcript": 4},
        }

    def test_an_unreadable_original_leaves_the_subject_unpinned_and_the_run_alive(self):
        subjects = [{"kind": "asset", "assetId": "a-1"}]
        with patch.object(worker, "_original_input_subjects", side_effect=RuntimeError("down")):
            worker._replay_subject_versions("t", subjects, original_execution_id="exec-1")
        assert subjects == [{"kind": "asset", "assetId": "a-1"}]
