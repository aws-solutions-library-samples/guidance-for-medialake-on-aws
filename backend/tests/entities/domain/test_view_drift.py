"""The drift plane's pure half — routing, the flag vocabulary, the row.

These rows are about the decisions, not the plumbing: which views one event invalidates,
which conclusion one result earns, and the two distinctions the whole plane turns on —
**deprecated vs removed**, and **clean vs unchecked**.

No AWS, no fixtures, no table. Everything here is a function of its arguments, which is the
point of `domain/view_drift.py` existing separately from the worker that calls it.
"""

from __future__ import annotations

import pytest
from domain.view_definitions import ROW_KIND_FLAGS, SCOPE_PLATFORM, SCOPE_TENANT, flags_sk
from domain.view_drift import (
    DETAIL_BLOCK_ARCHIVED,
    DETAIL_BLOCK_DEPRECATED,
    DETAIL_BLOCK_PUBLISHED,
    FLAG_KINDS,
    FLAG_STALE_BINDINGS,
    FLAG_TYPE_DEPRECATED,
    FLAG_TYPE_REMOVED,
    FLAG_UNCHECKED,
    FLAG_WORKFLOW_MISSING,
    PUBLISH_DETAIL_TYPES,
    RETIRE_DETAIL_TYPES,
    SCHEMA_DETAIL_TYPES,
    SEVERITY_ATTENTION,
    SEVERITY_INFO,
    TRIGGER_ENTITY_TYPE,
    TRIGGER_NONE,
    TRIGGER_PARTITION,
    TYPE_STATE_DEPRECATED,
    TYPE_STATE_PRESENT,
    TYPE_STATE_REMOVED,
    ViewFlag,
    build_flags_row,
    deleted_workflow_refs,
    flags_for,
    needs_attention,
    plan_revalidation,
    referenced_workflow_ids,
    type_state_for_detail_type,
)
from domain.view_semantics import SEVERITY_BLOCKING, SEVERITY_WARNING, SemanticFinding

_TENANT = "tenant-a"


def _detail(**kwargs):
    return {"tenant_id": _TENANT, "schema_id": "sch-1", **kwargs}


def _finding(code="ENTITYVIEW-021", severity=SEVERITY_BLOCKING) -> SemanticFinding:
    return SemanticFinding(
        code=code,
        field="sections.0.bindings.fields.0",
        rule="field-exists",
        message="x",
        severity=severity,
    )


# ---------------------------------------------------------------------------
# Trigger routing — the only thing between a busy publish stream and a full scan
# ---------------------------------------------------------------------------


class TestOneNamedTypeIsTheCheapCommonCase:
    def test_an_entity_publish_names_exactly_one_view(self):
        """``scope=entity`` carries the slug, and the slug IS what a view binds."""
        trigger = plan_revalidation(DETAIL_BLOCK_PUBLISHED, _detail(scope="entity", name="person"))
        assert (trigger.kind, trigger.entity_type_id) == (TRIGGER_ENTITY_TYPE, "person")
        assert trigger.tenant_id == _TENANT
        assert trigger.schema_id == "sch-1"

    def test_an_entity_publish_with_no_slug_falls_back_to_the_partition(self):
        """A publish that cannot name its type still invalidates something.

        Dropping it would be the quiet failure: an event arrived, a view's field set
        changed, and nothing was re-checked because one attribute was missing.
        """
        trigger = plan_revalidation(DETAIL_BLOCK_PUBLISHED, _detail(scope="entity"))
        assert trigger.kind == TRIGGER_PARTITION


class TestWhatFansOutToThePartitionAndWhy:
    @pytest.mark.parametrize(
        "detail_type,detail,reason",
        [
            (
                DETAIL_BLOCK_PUBLISHED,
                {"scope": "relationship", "name": "performedIn"},
                "a relationship is bound by slug, and the slug is not the entity type",
            ),
            (
                DETAIL_BLOCK_PUBLISHED,
                {"scope": "asset", "name": "image"},
                "asset fields ARE the saved-filter predicate set a gallery filters on",
            ),
            (DETAIL_BLOCK_DEPRECATED, {}, "carries no scope and no slug at all"),
            (DETAIL_BLOCK_ARCHIVED, {}, "carries no scope and no slug at all"),
        ],
    )
    def test_it_fans_out(self, detail_type, detail, reason):
        trigger = plan_revalidation(detail_type, _detail(**detail))
        assert trigger.kind == TRIGGER_PARTITION, reason
        assert trigger.entity_type_id is None

    def test_deprecate_and_archive_still_carry_their_schema_id(self):
        """It is the ONLY identifier those two events have, so it rides for the audit."""
        for detail_type in (DETAIL_BLOCK_DEPRECATED, DETAIL_BLOCK_ARCHIVED):
            assert plan_revalidation(detail_type, _detail()).schema_id == "sch-1"


class TestNothingToDoIsAnAnswerNotAnError:
    @pytest.mark.parametrize("scope", ["collection", "segment", "observation", "", None])
    def test_an_unrelated_publish_scope_is_a_noop(self, scope):
        """A definition binds none of these, so re-checking would be pure cost."""
        assert plan_revalidation(DETAIL_BLOCK_PUBLISHED, _detail(scope=scope)).kind == TRIGGER_NONE

    def test_an_unmodelled_detail_type_is_a_noop(self):
        """Returned rather than raised: an event we do not model must not enter a retry
        loop and fill a DLQ with things that will never become interesting."""
        assert plan_revalidation("SchemaMigrationRequested", _detail()).kind == TRIGGER_NONE

    @pytest.mark.parametrize("detail", [None, "nonsense", 42, []])
    def test_a_malformed_detail_does_not_explode(self, detail):
        trigger = plan_revalidation(DETAIL_BLOCK_PUBLISHED, detail)
        assert trigger.kind == TRIGGER_NONE
        assert trigger.tenant_id == ""

    def test_the_consumed_set_matches_the_type_catalogs(self):
        """Identical to what ``project_schema_types`` consumes, deliberately.

        The two workers answer different questions about the same facts. A detail-type
        one reacts to and the other ignores would mean a view judged against a catalog
        nobody updated.

        The block publish and only the BLOCK-level retire events: a block's lifecycle owns
        whether the TYPE exists, while ``BlockVersion*`` retires one major and leaves the
        type in service. The set under test is built from
        ``PUBLISH_DETAIL_TYPES + RETIRE_DETAIL_TYPES``, so it is asserted against those as
        well as spelled out, and adding a vocabulary cannot silently pass here.
        """
        assert SCHEMA_DETAIL_TYPES == PUBLISH_DETAIL_TYPES + RETIRE_DETAIL_TYPES
        assert SCHEMA_DETAIL_TYPES == (
            "BlockVersionPublished",
            "BlockDeprecated",
            "BlockArchived",
        )


# ---------------------------------------------------------------------------
# Deprecated vs removed — the distinction only the EVENT can make
# ---------------------------------------------------------------------------


class TestTypeStateComesFromTheEventNotTheProjection:
    """``project_schema_types`` withdraws the ``ENTITYTYPE#`` row for both deprecate and
    archive, so projection absence cannot tell them apart. The detail-type can, and using
    it also removes the ordering race with that worker entirely.
    """

    def test_deprecated_and_archived_are_different_states(self):
        assert type_state_for_detail_type(DETAIL_BLOCK_DEPRECATED) == TYPE_STATE_DEPRECATED
        assert type_state_for_detail_type(DETAIL_BLOCK_ARCHIVED) == TYPE_STATE_REMOVED

    @pytest.mark.parametrize("detail_type", [DETAIL_BLOCK_PUBLISHED, "Whatever", None, ""])
    def test_everything_else_asserts_nothing(self, detail_type):
        """``None`` means "this event says nothing about the type's state" — the caller
        then observes the projection, rather than a publish being read as a resurrection.
        """
        assert type_state_for_detail_type(detail_type) is None


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------


class TestAFlagIsAConclusionNotARule:
    def test_a_clean_result_earns_no_flags(self):
        assert (
            flags_for(
                findings=[],
                field_set_resolved=True,
                type_state=TYPE_STATE_PRESENT,
                deleted_workflows=frozenset(),
                scope=SCOPE_TENANT,
            )
            == []
        )

    def test_blocking_findings_become_ONE_flag_carrying_their_count(self):
        """The surface needs one glance per row; the specifics ride in ``findings``."""
        flags = flags_for(
            findings=[_finding(), _finding(code="ENTITYVIEW-022")],
            field_set_resolved=True,
            type_state=TYPE_STATE_PRESENT,
            deleted_workflows=frozenset(),
            scope=SCOPE_TENANT,
        )
        assert [f.kind for f in flags] == [FLAG_STALE_BINDINGS]
        assert flags[0].count == 2
        assert flags[0].severity == SEVERITY_ATTENTION

    def test_WARNINGS_alone_earn_no_stale_binding_flag(self):
        """Advisories are not drift.

        ``ENTITYVIEW-027`` (workflow) and ``-029`` (unknown binding key) are warnings, and
        a view whose only findings are advisory still resolves and still renders. Ranking
        that as "needs attention" would put a correctly-authored page in the same bucket
        as a broken one — and the workflow case has its own flag, from the projection.
        """
        flags = flags_for(
            findings=[_finding(code="ENTITYVIEW-027", severity=SEVERITY_WARNING)],
            field_set_resolved=True,
            type_state=TYPE_STATE_PRESENT,
            deleted_workflows=frozenset(),
            scope=SCOPE_TENANT,
        )
        assert flags == []

    def test_a_removed_type_is_flagged_distinctly_from_a_deprecated_one(self):
        removed = flags_for(
            findings=[],
            field_set_resolved=True,
            type_state=TYPE_STATE_REMOVED,
            deleted_workflows=frozenset(),
            scope=SCOPE_TENANT,
        )
        deprecated = flags_for(
            findings=[],
            field_set_resolved=True,
            type_state=TYPE_STATE_DEPRECATED,
            deleted_workflows=frozenset(),
            scope=SCOPE_TENANT,
        )
        assert [f.kind for f in removed] == [FLAG_TYPE_REMOVED]
        assert [f.kind for f in deprecated] == [FLAG_TYPE_DEPRECATED]
        # And they say different things, because the consequences differ: one page falls
        # back today, the other still resolves until the schema is archived.
        assert removed[0].message != deprecated[0].message

    def test_deleted_workflows_are_counted_not_listed(self):
        flags = flags_for(
            findings=[],
            field_set_resolved=True,
            type_state=TYPE_STATE_PRESENT,
            deleted_workflows=frozenset({"wf-1", "wf-2"}),
            scope=SCOPE_TENANT,
        )
        assert [f.kind for f in flags] == [FLAG_WORKFLOW_MISSING]
        assert flags[0].count == 2

    def test_the_type_flag_comes_FIRST_when_several_fire(self):
        """Order is the reading order. "The type is gone" explains the stale bindings
        underneath it, so a surface truncating to one chip shows the cause, not a symptom.
        """
        flags = flags_for(
            findings=[_finding()],
            field_set_resolved=False,
            type_state=TYPE_STATE_REMOVED,
            deleted_workflows=frozenset({"wf-1"}),
            scope=SCOPE_TENANT,
        )
        assert [f.kind for f in flags] == [
            FLAG_TYPE_REMOVED,
            FLAG_STALE_BINDINGS,
            FLAG_WORKFLOW_MISSING,
            FLAG_UNCHECKED,
        ]

    def test_every_kind_it_can_emit_is_declared(self):
        """``FLAG_KINDS`` is what a surface builds its chip vocabulary from, so an
        emittable kind missing from it is a chip nobody renders."""
        emitted = {
            f.kind
            for state in (TYPE_STATE_REMOVED, TYPE_STATE_DEPRECATED)
            for f in flags_for(
                findings=[_finding()],
                field_set_resolved=False,
                type_state=state,
                deleted_workflows=frozenset({"wf"}),
                scope=SCOPE_TENANT,
            )
        }
        assert emitted <= set(FLAG_KINDS)
        assert emitted == set(FLAG_KINDS)


class TestUncheckedIsNotClean:
    """The honest fourth state. Without it, "no flags" would mean two different things."""

    def test_an_unresolved_field_set_says_so(self):
        flags = flags_for(
            findings=[],
            field_set_resolved=False,
            type_state=TYPE_STATE_PRESENT,
            deleted_workflows=frozenset(),
            scope=SCOPE_TENANT,
        )
        assert [f.kind for f in flags] == [FLAG_UNCHECKED]

    def test_unchecked_is_never_the_admins_problem(self):
        """Informational even on a TENANT view, and that is the load-bearing part.

        An ungoverned type resolves no field set, ever. Ranking that as attention would
        park every view of every ungoverned type permanently in the needs-attention
        bucket, which would train an admin to ignore the bucket.
        """
        flags = flags_for(
            findings=[],
            field_set_resolved=False,
            type_state=TYPE_STATE_PRESENT,
            deleted_workflows=frozenset(),
            scope=SCOPE_TENANT,
        )
        assert flags[0].severity == SEVERITY_INFO
        assert needs_attention(flags) is False


class TestAPlatformSeedsProblemsAreNotTheTenantsToFix:
    """The AC's last clause: SYSTEM-partition findings route to the ops plane "while the
    tenant surface shows an informational state". A tenant admin cannot edit a platform
    seed, so an attention flag there is an alarm with no action behind it.
    """

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"type_state": TYPE_STATE_REMOVED},
            {"type_state": TYPE_STATE_DEPRECATED},
            {"findings": [_finding()]},
            {"deleted_workflows": frozenset({"wf-1"})},
        ],
    )
    def test_the_same_conclusion_is_informational_on_a_platform_view(self, kwargs):
        base = {
            "findings": [],
            "field_set_resolved": True,
            "type_state": TYPE_STATE_PRESENT,
            "deleted_workflows": frozenset(),
        }
        tenant = flags_for(**{**base, **kwargs, "scope": SCOPE_TENANT})
        platform = flags_for(**{**base, **kwargs, "scope": SCOPE_PLATFORM})

        # Same conclusions, in the same order — only the severity moves.
        assert [f.kind for f in tenant] == [f.kind for f in platform]
        assert all(f.severity == SEVERITY_ATTENTION for f in tenant)
        assert all(f.severity == SEVERITY_INFO for f in platform)
        assert needs_attention(tenant) is True
        assert needs_attention(platform) is False


# ---------------------------------------------------------------------------
# Workflow references
# ---------------------------------------------------------------------------


class TestWorkflowReferencesAreReadTolerantly:
    def test_it_collects_the_bound_ids(self):
        definition = {
            "actions": [
                {"placement": "header", "workflowId": "wf-1"},
                {"placement": "header", "workflowId": "wf-2"},
                {"placement": "header", "workflowId": "wf-1"},
            ]
        }
        assert referenced_workflow_ids(definition) == frozenset({"wf-1", "wf-2"})

    @pytest.mark.parametrize(
        "definition",
        [
            None,
            {},
            {"actions": None},
            {"actions": "nonsense"},
            {"actions": [None, {}, {"workflowId": ""}, {"workflowId": 7}]},
        ],
    )
    def test_any_body_shape_produces_a_check_rather_than_a_crash(self, definition):
        """The drift plane re-reads STORED bodies of any age, including ones written
        before a contract tightening. A body it cannot parse must still be checkable."""
        assert referenced_workflow_ids(definition) == frozenset()


class TestTheRowCannotGrowPastWhatDynamoWillStore:
    """A 400 KB item limit, and the row that would breach it belongs to the worst view.

    An uncapped findings list is not "a large row" — it is a PutItem that fails, and it
    fails precisely for the views whose flags matter most. So the list is a sample and the
    counts stay true.
    """

    def _findings(self, count):
        from domain.view_semantics import SemanticFinding

        return [
            SemanticFinding(f"ENTITYVIEW-{i:03d}", f"sections.{i}", "m", "f") for i in range(count)
        ]

    def _row(self, findings):
        from domain.view_drift import build_flags_row

        return build_flags_row(
            entity_type_id="person",
            scope=SCOPE_TENANT,
            flags=[],
            findings=findings,
            field_set_resolved=True,
            checked_version=1,
            trigger=DETAIL_BLOCK_PUBLISHED,
            checked_by="event:e",
            now="2026-08-14T00:00:00Z",
        )

    def test_an_ordinary_number_of_findings_is_stored_whole_and_unmarked(self):
        from domain.view_drift import MAX_STORED_FINDINGS

        row = self._row(self._findings(MAX_STORED_FINDINGS))
        assert len(row["findings"]) == MAX_STORED_FINDINGS
        assert "findings_truncated" not in row

    def test_a_pathological_number_is_truncated(self):
        from domain.view_drift import MAX_STORED_FINDINGS

        row = self._row(self._findings(MAX_STORED_FINDINGS + 50))
        assert len(row["findings"]) == MAX_STORED_FINDINGS

    def test_truncation_is_DECLARED_not_silent(self):
        """A surface reading a capped list would otherwise present it as the whole story."""
        from domain.view_drift import MAX_STORED_FINDINGS

        row = self._row(self._findings(MAX_STORED_FINDINGS + 50))
        assert row["findings_truncated"] is True
        assert row["findings_total"] == MAX_STORED_FINDINGS + 50

    def test_the_FLAG_count_still_reports_the_true_total(self):
        """The number an admin acts on comes from the flag, not from the sampled list."""
        from domain.view_drift import MAX_STORED_FINDINGS, flags_for

        findings = self._findings(MAX_STORED_FINDINGS + 50)
        flags = flags_for(
            findings=findings,
            field_set_resolved=True,
            type_state=TYPE_STATE_PRESENT,
            deleted_workflows=frozenset(),
            scope=SCOPE_TENANT,
        )
        assert flags[0].count == MAX_STORED_FINDINGS + 50


class TestOnlyObservedDeletionAccuses:
    """An INTERSECTION with what we know is gone, never a difference from what we know
    exists. That inversion is what makes the flag sound on a projection nobody backfilled.
    """

    def test_a_tombstoned_reference_is_flagged(self):
        definition = {"actions": [{"workflowId": "wf-1"}, {"workflowId": "wf-gone"}]}
        assert deleted_workflow_refs(definition, frozenset({"wf-gone"})) == frozenset({"wf-gone"})

    def test_nothing_known_deleted_accuses_nobody(self):
        """The mass-false-flag guard, in one line.

        The set-difference formulation would have flagged every workflow in every tenant
        the day this shipped, because a projection with no backfill knows almost nothing.
        """
        definition = {"actions": [{"workflowId": "wf-1"}]}
        assert deleted_workflow_refs(definition, frozenset()) == frozenset()

    def test_a_tombstone_for_an_UNBOUND_workflow_is_not_this_view_s_problem(self):
        """Deleting a pipeline no view references must not flag a view."""
        definition = {"actions": [{"workflowId": "wf-1"}]}
        assert deleted_workflow_refs(definition, frozenset({"wf-other"})) == frozenset()

    def test_the_set_difference_helper_is_GONE(self):
        """``missing_workflow_ids`` took a "known" set and returned everything absent from
        it. Left in place it would keep offering the unsound reading to the next caller."""
        import domain.view_drift as module

        assert not hasattr(module, "missing_workflow_ids")


# ---------------------------------------------------------------------------
# The row
# ---------------------------------------------------------------------------


class TestTheFlagsRow:
    def _row(self, **kwargs):
        base = {
            "entity_type_id": "person",
            "scope": SCOPE_TENANT,
            "flags": [],
            "findings": [],
            "field_set_resolved": True,
            "checked_version": 3,
            "trigger": DETAIL_BLOCK_PUBLISHED,
            "checked_by": "event:abc",
            "now": "2026-08-14T00:00:00Z",
        }
        return build_flags_row(**{**base, **kwargs})

    def test_it_lands_on_the_carrier_SK_story_1_1_reserved(self):
        """``flags_sk`` has existed with no writer since the views table was introduced, precisely so no later
        story would invent a second spelling. This is its writer."""
        row = self._row()
        assert row["SK"] == flags_sk("person") == "VIEW#person#FLAGS"
        assert row["row_kind"] == ROW_KIND_FLAGS

    def test_it_carries_NO_pk(self):
        """The repository stamps the tenant partition through the shared builder; the
        domain layer never sees a partition key."""
        assert "PK" not in self._row()

    def test_a_clean_check_still_writes_a_row(self):
        """ "Never checked" (no row) and "checked, clean" (empty flags + a timestamp) are
        different facts, and the management surface needs both — collapsing them lets a
        never-checked view read as healthy."""
        row = self._row()
        assert row["flags"] == []
        assert row["needs_attention"] is False
        assert row["checked_at"] == "2026-08-14T00:00:00Z"

    def test_needs_attention_is_derived_from_the_flags_it_ships_with(self):
        attention = ViewFlag(kind=FLAG_STALE_BINDINGS, severity=SEVERITY_ATTENTION, message="m")
        info = ViewFlag(kind=FLAG_UNCHECKED, severity=SEVERITY_INFO, message="m")
        assert self._row(flags=[attention])["needs_attention"] is True
        assert self._row(flags=[info])["needs_attention"] is False
        assert self._row(flags=[info, attention])["needs_attention"] is True

    def test_findings_are_serialized_dicts_not_dataclasses(self):
        row = self._row(findings=[_finding()])
        assert row["findings"] == [_finding().to_dict()]
        assert row["findings"][0]["code"] == "ENTITYVIEW-021"

    def test_the_checked_version_pins_WHICH_body_was_judged(self):
        """Without it a flag could be read as applying to a version published after the
        check — the reading that turns a resolved problem into a permanent one."""
        assert self._row(checked_version=7)["checked_version"] == 7
        assert self._row(checked_version=None)["checked_version"] is None

    def test_a_count_is_omitted_when_a_number_is_not_the_point(self):
        singular = ViewFlag(kind=FLAG_TYPE_REMOVED, severity=SEVERITY_ATTENTION, message="m")
        counted = ViewFlag(
            kind=FLAG_STALE_BINDINGS, severity=SEVERITY_ATTENTION, message="m", count=3
        )
        assert "count" not in singular.to_dict()
        assert counted.to_dict()["count"] == 3
