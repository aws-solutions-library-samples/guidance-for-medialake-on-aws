"""Tests for the provenance projections.

Pure, because every decision under test is a decision: which creation outcomes mean
"the tenant has this", whether an entry with no live resources still reads as imported,
and which field carries an entry's id per plane. None of those need a table, and
putting them behind one would hide that they are policy rather than plumbing.
"""

from __future__ import annotations

import pytest

from templates.domain.lineage import (
    DESTINATIONS_WITH_REMOVAL_SIGNALS,
    ENTRY_ID_FIELD_BY_PLANE,
    IMPORTABLE_DESTINATIONS,
    REMOVED_BY_DESTINATION,
    REMOVED_BY_ROLLBACK,
    ResourceLineage,
    classify_lifecycle_event,
    entry_key,
    entry_ref_for_doc,
    landed_resources,
    lineage_rows_for_job,
    lineage_sk,
    runtime_id_from_detail,
    split_entry_key,
)


def _states(**rows):
    """`logical_id -> row`, defaulting the fields the fold does not read."""
    return {
        logical_id: {
            "create_status": row.get("create_status", "pending"),
            "rollback_status": row.get("rollback_status", "none"),
            "runtime_resource_id": row.get("runtime_resource_id"),
            "possibly_created": row.get("possibly_created", False),
        }
        for logical_id, row in rows.items()
    }


ENTRY = {"plane": "package", "entry_id": "pkg-1", "version": "1.2.0"}
PLAN = {
    "resources": [
        {"resource_logical_id": "app", "destination": "pipelines"},
        {"resource_logical_id": "brain", "destination": "agents"},
    ]
}


class TestEntryKey:
    def test_the_key_is_qualified_by_plane(self):
        # The design writes the sort key as `IMPORTEDENTRY#{entryId}`, but entry ids are
        # only unique *within* a plane — the catalog table namespaces them by sort-key
        # prefix and the shipped library uses slugs. Unqualified, one aggregate would
        # serve two different catalog entries and the badge would simply be right for
        # the wrong row.
        assert entry_key("package", "default-video-pipeline") != entry_key(
            "resource", "default-video-pipeline"
        )

    def test_the_key_round_trips(self):
        assert split_entry_key(entry_key("internal_template", "tpl-9")) == (
            "internal_template",
            "tpl-9",
        )

    def test_an_entry_id_containing_the_separator_keeps_its_tail(self):
        # `partition` splits on the first colon, so the plane is unambiguous even if
        # an id contains one. Asserted because a `split(":")` here would silently
        # truncate such an id and look up an aggregate that does not exist.
        assert split_entry_key("package:a:b") == ("package", "a:b")


class TestEntryRefForDoc:
    @pytest.mark.parametrize(
        ("doc", "expected"),
        [
            ({"doc_type": "package", "package_id": "p-1"}, ("package", "p-1")),
            ({"doc_type": "resource", "standalone_resource_id": "r-1"}, ("resource", "r-1")),
            (
                {"doc_type": "internal_template", "template_id": "t-1"},
                ("internal_template", "t-1"),
            ),
        ],
    )
    def test_each_plane_reads_its_own_id_field(self, doc, expected):
        assert entry_ref_for_doc(doc) == expected

    def test_an_unknown_doc_type_is_unkeyable_rather_than_fatal(self):
        # A listing that cannot key one row must still render the page; the row just
        # carries no answer.
        assert entry_ref_for_doc({"doc_type": "something_new", "id": "x"}) is None

    def test_a_missing_id_is_unkeyable(self):
        assert entry_ref_for_doc({"doc_type": "package"}) is None

    def test_the_field_mapping_covers_exactly_the_three_planes(self):
        assert set(ENTRY_ID_FIELD_BY_PLANE) == {"package", "resource", "internal_template"}


class TestLineageKey:
    def test_the_key_pairs_destination_with_runtime_id(self):
        # Runtime ids are minted by five independent domains, so two destinations can
        # legitimately hand back the same string. Only the pair is unique.
        assert lineage_sk("pipelines", "abc") != lineage_sk("agents", "abc")

    def test_the_key_carries_the_declared_prefix(self):
        assert lineage_sk("pipelines", "p-1") == "LINEAGE#pipelines#p-1"


class TestLandedResources:
    def test_the_destination_comes_from_the_plan(self):
        landed = landed_resources(
            _states(brain={"create_status": "created", "runtime_resource_id": "agent-1"}), PLAN
        )
        assert landed[0].destination == "agents"


class TestLineageRowsForJob:
    def test_each_landed_resource_resolves_to_its_exact_source(self):
        rows = lineage_rows_for_job(
            entry=ENTRY,
            resource_states=_states(
                app={"create_status": "created", "runtime_resource_id": "pipe-1"}
            ),
            plan=PLAN,
            job_id="job-7",
            at="2026-07-29T00:00:00Z",
        )
        assert len(rows) == 1
        row = rows[0]
        assert (row.plane, row.entry_id, row.entry_version) == ("package", "pkg-1", "1.2.0")
        assert (row.destination, row.runtime_resource_id) == ("pipelines", "pipe-1")
        assert row.resource_logical_id == "app"
        assert row.job_id == "job-7"
        assert row.live is True

    def test_a_new_row_has_no_destination_baseline_yet(self):
        # Nothing has been read back at creation time. The read-back happens at the end
        # of the import, once activation has finished writing.
        rows = lineage_rows_for_job(
            entry=ENTRY,
            resource_states=_states(
                app={"create_status": "created", "runtime_resource_id": "pipe-1"}
            ),
            plan=PLAN,
            job_id="job-7",
            at="2026-07-29T00:00:00Z",
        )
        assert rows[0].destination_updated_at == ""

    def test_the_version_is_the_resolved_one_not_a_range(self):
        # Provenance that depended on when it was asked would not be provenance.
        rows = lineage_rows_for_job(
            entry={"plane": "package", "entry_id": "pkg-1", "version": "1.2.0"},
            resource_states=_states(
                app={"create_status": "created", "runtime_resource_id": "pipe-1"}
            ),
            plan=PLAN,
            job_id="j",
            at="t",
        )
        assert rows[0].entry_version == "1.2.0"

    def test_a_row_with_no_destination_is_not_keyable_and_is_dropped(self):
        # An empty destination segment would collide with every other such row.
        rows = lineage_rows_for_job(
            entry=ENTRY,
            resource_states=_states(
                ghost={"create_status": "created", "runtime_resource_id": "x-1"}
            ),
            plan={"resources": []},
            job_id="j",
            at="t",
        )
        assert rows == ()

    def test_resources_that_never_landed_are_absent_rather_than_null_mapped(self):
        rows = lineage_rows_for_job(
            entry=ENTRY,
            resource_states=_states(
                app={"create_status": "failed", "runtime_resource_id": None},
                brain={"create_status": "created", "runtime_resource_id": "agent-1"},
            ),
            plan=PLAN,
            job_id="j",
            at="t",
        )
        assert [row.resource_logical_id for row in rows] == ["brain"]


class TestLifecycleVocabulary:
    @pytest.mark.parametrize(
        ("source", "detail_type", "destination", "id_field"),
        [
            ("media-lake.pipelines", "PipelineDeleted", "pipelines", "pipeline_id"),
            ("media-lake.nodes", "NodeDeleted", "nodes", "node_id"),
            ("media-lake.agents", "AgentDeleted", "agents", "agent_id"),
            ("media-lake.prompts", "PromptArchived", "prompts", "prompt_id"),
            ("media-lake.schema", "BlockArchived", "schemas", "block_id"),
        ],
    )
    def test_each_removal_is_classified(self, source, detail_type, destination, id_field):
        signal = classify_lifecycle_event(source, detail_type)
        assert signal is not None
        assert signal.destination == destination
        assert signal.id_field == id_field
        assert signal.live is False

    def test_an_archive_counts_as_a_removal(self):
        # Prompts and schemas archive rather than delete. Reading only `*Deleted`
        # events would leave every archived prompt marked live forever.
        assert classify_lifecycle_event("media-lake.prompts", "PromptArchived").live is False

    def test_a_restore_puts_liveness_back(self):
        # Liveness is NOT monotonically decreasing. A consumer that only ever removed
        # would leave a restored prompt's entry looking un-imported while it runs.
        signal = classify_lifecycle_event("media-lake.prompts", "PromptRestored")
        assert signal.live is True
        assert signal.destination == "prompts"

    def test_the_schema_domains_source_is_singular_while_its_destination_is_plural(self):
        # A real mismatch that belongs in one table rather than in a reader's memory.
        assert classify_lifecycle_event("media-lake.schema", "BlockArchived").destination == (
            "schemas"
        )
        assert classify_lifecycle_event("media-lake.schemas", "BlockArchived") is None

    def test_the_retired_schema_archive_event_is_not_a_signal(self):
        # Schema imports create blocks; the record-level `SchemaArchived` has no
        # publisher for anything an import created, so it is not in the vocabulary.
        assert classify_lifecycle_event("media-lake.schema", "SchemaArchived") is None

    def test_a_v2_block_archive_is_the_schema_removal_signal(self):
        # An imported schema is a block whose runtime id is a blockId. Without this
        # signal a tenant-archived imported block stayed marked live forever — the
        # orphaned-schema-imports bug.
        signal = classify_lifecycle_event("media-lake.schema", "BlockArchived")
        assert signal is not None
        assert signal.destination == "schemas"
        assert signal.id_field == "block_id"
        assert signal.live is False

    def test_archiving_one_major_is_not_a_block_removal(self):
        # After an update mints major 2, archiving major 1 is routine housekeeping
        # on a block that is as alive as ever — and lineage is keyed by the block's
        # runtime id, so mapping the version event would mark the whole import
        # removed on the first post-update cleanup.
        assert classify_lifecycle_event("media-lake.schema", "BlockVersionArchived") is None
        assert classify_lifecycle_event("media-lake.schema", "BlockVersionDeprecated") is None

    def test_an_unlisted_event_means_nothing_here(self):
        # The vocabulary is closed: Templates sees the whole bus and most of its
        # traffic is about resources it never created.
        assert classify_lifecycle_event("media-lake.assets", "AssetPermanentlyDeleted") is None
        assert classify_lifecycle_event("media-lake.pipelines", "PipelineUpdated") is None

    def test_every_importable_destination_has_a_removal_signal(self):
        # A destination an import can create into, with nothing that reports its
        # deletions, would leave its resources marked live forever — and adding a
        # destination is a one-line change in a different module.
        assert IMPORTABLE_DESTINATIONS <= DESTINATIONS_WITH_REMOVAL_SIGNALS


class TestRuntimeIdExtraction:
    def test_the_snake_case_key_is_read(self):
        signal = classify_lifecycle_event("media-lake.pipelines", "PipelineDeleted")
        assert runtime_id_from_detail({"pipeline_id": "p-1"}, signal) == "p-1"

    def test_the_camel_case_key_is_accepted_too(self):
        # The id is the one field whose absence turns the consumer into a silent
        # no-op, so its spelling is not trusted to hold across six publishers.
        signal = classify_lifecycle_event("media-lake.pipelines", "PipelineDeleted")
        assert runtime_id_from_detail({"pipelineId": "p-1"}, signal) == "p-1"

    def test_a_missing_id_is_empty_rather_than_a_guess(self):
        signal = classify_lifecycle_event("media-lake.pipelines", "PipelineDeleted")
        assert runtime_id_from_detail({"id": "p-1"}, signal) == ""


class TestResourceLineageReadModel:
    def test_a_removed_resource_records_when_and_why(self):
        lineage = ResourceLineage(
            destination="pipelines",
            runtime_resource_id="pipe-1",
            plane="package",
            entry_id="pkg-1",
            entry_version="1.0.0",
            resource_logical_id="app",
            job_id="job-1",
            live=False,
            removed_at="2026-07-29T00:00:00Z",
            removed_reason=REMOVED_BY_ROLLBACK,
        )
        payload = lineage.to_api_response()
        assert payload["live"] is False
        # snake_case here; the response envelope camelCases on the way out.
        assert payload["removed_reason"] == REMOVED_BY_ROLLBACK
        assert payload["removed_at"] == "2026-07-29T00:00:00Z"

    def test_the_two_removal_reasons_are_distinct(self):
        # The destination's own delete is the tenant acting on the resource; a rollback
        # is Templates cleaning up its own failed work. Lineage requires the rolled-back
        # mapping be retained and *marked*, which needs the reason to be sayable.
        assert REMOVED_BY_DESTINATION != REMOVED_BY_ROLLBACK


class TestModificationBaseline:
    """Which clock answers "has the tenant touched this?".

    `created_at` is our clock at creation and is the wrong answer, because an import does
    not stop writing when it creates: every hydrated pipeline is deployed as part of being
    hydrated. Measured from creation, an untouched resource reads as modified forever —
    the F1 defect that stopped any corrected default pipeline reaching a tenant.
    """

    def _row(self, **overrides) -> ResourceLineage:
        fields = {
            "destination": "pipelines",
            "runtime_resource_id": "pipe-1",
            "plane": "package",
            "entry_id": "pkg-1",
            "entry_version": "1.2.0",
            "resource_logical_id": "app",
            "job_id": "job-7",
            "created_at": "2026-07-29T22:51:21Z",
        }
        fields.update(overrides)
        return ResourceLineage(**fields)

    def test_the_destinations_own_stamp_wins(self):
        row = self._row(destination_updated_at="2026-07-29T22:51:52.635044Z")
        assert row.modification_baseline == "2026-07-29T22:51:52.635044Z"

    def test_it_falls_back_to_our_creation_clock(self):
        # A row written before the read-back existed, or one whose read-back failed. The
        # fallback keeps the old over-conservative behaviour, which errs to retention.
        assert self._row().modification_baseline == "2026-07-29T22:51:21Z"

    def test_the_fallback_is_not_silently_empty(self):
        # An empty baseline reads as "we do not know when we wrote it", which retains.
        # That is safe, but it must come from an actually-absent creation time.
        assert self._row(created_at="").modification_baseline == ""

    def test_provenance_is_not_overwritten_by_the_baseline(self):
        # Two different facts: when *we* made it, and when the destination last wrote it.
        row = self._row(destination_updated_at="2026-07-29T22:51:52.635044Z")
        assert row.created_at == "2026-07-29T22:51:21Z"
        assert row.created_at != row.modification_baseline
