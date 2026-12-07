"""The drift-plane worker, end to end over a moto-backed table.

Moto rather than mocks, deliberately. The pure routing and the flag vocabulary are already
exhaustively covered by `test_view_drift.py` / `test_workflow_projection.py`; what is left
worth asserting is the part those cannot see — that an event reaching this Lambda ends with
a FLAGS row on the right partition, carrying the conclusions the validator actually reached
against the facts actually stored. A mocked repository would let every one of those rows
pass while the writes went nowhere.

The suite is organised around the four claims in the AC:

* affected views re-validate and findings land on the FLAGS carrier row;
* type-level drift is flagged distinctly and a dead type falls back;
* the worker maintains the workflow projection, and a missing workflow flags the view;
* SYSTEM-partition findings are informational on the tenant surface.
"""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

_TENANT = "tenant-a"
_TABLE = "test-entity-views-table"
_ENTITIES_TABLE = "test-entities-table"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    # Powertools needs SOMETHING here or `Metrics.flush` raises. These are deliberately
    # obvious test values rather than a copy of the deployed identity: an earlier version
    # of this fixture set them to plausible-looking production strings, which made every
    # row in this file pass while the deployed functions published under a namespace and
    # `service` dimension no alarm was watching. The real identity is a property of the
    # stack, so it is pinned in `infra/tests/stacks/test_entity_service_stack.py` where
    # the synthesized template can actually be read.
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "unit-test-service")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "UnitTest/Namespace")
    monkeypatch.setenv("ENTITY_VIEWS_TABLE_NAME", _TABLE)
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", _ENTITIES_TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", _ENTITIES_TABLE)


@pytest.fixture(autouse=True)
def resolvable_field_set(monkeypatch):
    """A resolvable field set for the type under test.

    Without this every row in the file would additionally collect the ``unchecked`` flag,
    because a Lambda with no shared API base URL cannot resolve a compiled artifact
    and the never-false-flag rule then correctly refuses to judge any binding. That is real
    behaviour — ``TestUncheckedIsNotAClean Bill Of Health`` below turns this fixture off and
    asserts it — but leaving it on by default would mean every assertion about a REAL
    finding was reading around an artifact of the harness.
    """
    import infra.semantic_resolution as resolution
    from domain.view_semantics import FieldSet

    monkeypatch.setattr(
        resolution,
        "_field_sets",
        lambda tenant_id, entity_type_id: (
            {entity_type_id: FieldSet(names=frozenset({"name"}), types={"name": "string"})}
            if entity_type_id
            else {}
        ),
    )


@pytest.fixture
def tables():
    """Both tables the drift plane touches, plus the module-level client resets.

    The views table carries the ACTIVE bodies and the FLAGS rows; the entities table
    carries the ``ENTITYTYPE#`` projection (which answers the type-state question for the
    sweep) and the ``WORKFLOW#`` projection.
    """
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        for name in (_TABLE, _ENTITIES_TABLE):
            dynamodb.create_table(
                TableName=name,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        import infra.repositories as entities_repo
        import infra.views_repository as views_repo

        entities_repo._dynamodb_resource = None
        views_repo._dynamodb_resource = None
        views_repo._ll_client = None
        yield dynamodb
        entities_repo._dynamodb_resource = None
        views_repo._dynamodb_resource = None
        views_repo._ll_client = None


# ---------------------------------------------------------------------------
# Seeding helpers
# ---------------------------------------------------------------------------


def _views_repo():
    from infra.views_repository import ViewsRepository

    return ViewsRepository()


def _entities_repo():
    from infra.repositories import EntityRepository

    return EntityRepository()


def _definition(entity_type_id="person", *, sections=None, actions=None, header=None):
    return {
        "schemaVersion": "1",
        "entityTypeId": entity_type_id,
        "scope": "tenant",
        "header": header if header is not None else {"titleBinding": "name"},
        "sections": sections
        if sections is not None
        else [{"id": "meta", "component": "metadata-table", "bindings": {"namespace": "ns"}}],
        **({"actions": actions} if actions is not None else {}),
    }


def _publish_active(
    partition, entity_type_id="person", *, definition=None, version=1, scope="tenant"
):
    """Write an ACTIVE row directly — the drift plane only ever READS published bodies."""
    from domain.view_definitions import build_active_row

    _views_repo().put_active(
        partition,
        entity_type_id,
        build_active_row(
            entity_type_id=entity_type_id,
            scope=scope,
            definition=definition or _definition(entity_type_id),
            version=version,
            published_by="user-1",
            published_at="2026-08-14T00:00:00Z",
        ),
    )


def _seed_type(partition, entity_type_id="person", schema_id="sch-person"):
    _entities_repo().upsert_entity_type(
        partition, schema_id, slug=entity_type_id, display_name=entity_type_id.title()
    )


def _sqs(envelopes):
    return {
        "Records": [
            {
                "messageId": f"msg-{i}",
                "body": json.dumps(env),
                "receiptHandle": f"handle-{i}",
                "eventSource": "aws:sqs",
            }
            for i, env in enumerate(envelopes)
        ]
    }


def _schema_event(detail_type, **detail):
    """A block event. ``name`` is the bare type id; the event carries the namespace."""
    name = detail.pop("name", None)
    if name is not None:
        scope = detail.get("scope")
        detail["namespace"] = f"{scope}.{name}" if scope in ("entity", "relationship") else name
    return {
        "id": "evt-schema-1",
        "source": "media-lake.schema",
        "detail-type": detail_type,
        "detail": {"tenant_id": _TENANT, "block_id": "sch-person", **detail},
        "time": "2026-08-14T00:00:00Z",
    }


def _pipeline_event(detail_type, **detail):
    return {
        "id": "evt-pipeline-1",
        "source": "media-lake.pipelines",
        "detail-type": detail_type,
        "detail": {"tenant_id": _TENANT, "pipeline_id": "wf-1", **detail},
        "time": "2026-08-14T00:00:00Z",
    }


def _run(event, lambda_context):
    from workers.revalidate_views.handler import handler

    return handler(event, lambda_context)


def _flags(partition, entity_type_id="person"):
    return _views_repo().get_flags(partition, entity_type_id)


# ---------------------------------------------------------------------------
# Affected views re-validate, findings land on the FLAGS row
# ---------------------------------------------------------------------------


class TestFindingsLandOnTheFlagsCarrierRow:
    def test_a_clean_view_gets_a_row_saying_so(self, tables, lambda_context):
        """ "Never checked" and "checked, clean" must be distinguishable.

        The row is the only place that distinction can live, which is why a clean result
        writes one instead of deleting it.
        """
        _seed_type(_TENANT)
        _publish_active(_TENANT)
        assert _flags(_TENANT) is None  # never checked

        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        row = _flags(_TENANT)
        assert row is not None
        assert row["flags"] == []
        assert row["needs_attention"] is False
        assert row["checked_at"]

    def test_it_records_WHICH_version_it_judged(self, tables, lambda_context):
        """Without this a flag could be read as applying to a version published after the
        check — the reading that turns a resolved problem into a permanent one."""
        _seed_type(_TENANT)
        _publish_active(_TENANT, version=7)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert _flags(_TENANT)["checked_version"] == 7

    def test_it_records_the_trigger_and_the_event_that_caused_it(self, tables, lambda_context):
        _seed_type(_TENANT)
        _publish_active(_TENANT)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        row = _flags(_TENANT)
        assert row["trigger"] == "BlockVersionPublished"
        assert row["checked_by"] == "event:evt-schema-1"

    def test_a_view_that_no_longer_passes_the_PUBLISH_gate_is_flagged_with_specifics(
        self, tables, lambda_context
    ):
        """The drift plane's whole claim: this view would not pass the gate it passed.

        A page of only chrome trips ``ENTITYVIEW-025``, which is a PUBLISH-only rule — and
        running the publish gate rather than the save-time rules is the point. An ACTIVE
        row IS a published document, so the publish-only rules are exactly the ones that
        should still hold.
        """
        _seed_type(_TENANT)
        _publish_active(
            _TENANT,
            definition=_definition(
                sections=[{"id": "help", "component": "help-block", "helpText": {"body": "hi"}}]
            ),
        )
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        row = _flags(_TENANT)
        assert [f["kind"] for f in row["flags"]] == ["stale-bindings"]
        assert row["needs_attention"] is True
        # The SPECIFICS ride underneath — the drift chip's "with specific stale bindings".
        assert {f["code"] for f in row["findings"]} == {"ENTITYVIEW-025"}
        assert row["flags"][0]["count"] == 1

    def test_only_the_NAMED_type_is_re_checked_on_an_entity_publish(self, tables, lambda_context):
        """The cheap common case stays cheap: one named type, one view."""
        _seed_type(_TENANT, "person")
        _seed_type(_TENANT, "location", schema_id="sch-location")
        _publish_active(_TENANT, "person")
        _publish_active(_TENANT, "location")

        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        assert _flags(_TENANT, "person") is not None
        assert _flags(_TENANT, "location") is None

    def test_a_relationship_publish_re_checks_the_WHOLE_partition(self, tables, lambda_context):
        """A relationship is bound by slug, and the slug is not the entity type — so no
        view can be excluded by name."""
        _seed_type(_TENANT, "person")
        _seed_type(_TENANT, "location", schema_id="sch-location")
        _publish_active(_TENANT, "person")
        _publish_active(_TENANT, "location")

        _run(
            _sqs(
                [_schema_event("BlockVersionPublished", scope="relationship", name="performedIn")]
            ),
            lambda_context,
        )

        assert _flags(_TENANT, "person") is not None
        assert _flags(_TENANT, "location") is not None

    def test_DRAFTS_are_not_flagged(self, tables, lambda_context):
        """Only published views. A draft is re-validated on every save by the semantic
        gate, and one mid-composition legitimately fails the publish-only rules — flagging
        it would report a defect that is just an author at work.
        """
        from domain.view_definitions import build_draft_row

        _seed_type(_TENANT)
        _views_repo().put_draft(
            _TENANT,
            "person",
            build_draft_row(
                entity_type_id="person",
                scope="tenant",
                definition=_definition(sections=[]),
                revision=1,
                actor="user-1",
                now="2026-08-14T00:00:00Z",
            ),
            expected_revision=None,
        )
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert _flags(_TENANT) is None

    def test_an_unrelated_publish_scope_writes_nothing(self, tables, lambda_context):
        _seed_type(_TENANT)
        _publish_active(_TENANT)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="collection", name="album")]),
            lambda_context,
        )
        assert _flags(_TENANT) is None

    def test_a_re_check_REPLACES_the_previous_conclusion(self, tables, lambda_context):
        """A put, not a merge. A problem that has been fixed must leave the row, or a
        resolved flag would sit there forever."""
        _seed_type(_TENANT)
        _publish_active(
            _TENANT,
            definition=_definition(
                sections=[{"id": "help", "component": "help-block", "helpText": {"body": "hi"}}]
            ),
        )
        event = _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")])
        _run(event, lambda_context)
        assert _flags(_TENANT)["needs_attention"] is True

        _publish_active(_TENANT, definition=_definition(), version=2)
        _run(event, lambda_context)
        row = _flags(_TENANT)
        assert row["flags"] == []
        assert row["findings"] == []
        assert row["needs_attention"] is False


# ---------------------------------------------------------------------------
# Type-level drift, distinctly
# ---------------------------------------------------------------------------


class TestTypeLevelDriftIsFlaggedDistinctly:
    def test_a_type_whose_projection_row_is_gone_is_reported_as_removed(
        self, tables, lambda_context
    ):
        """No ``ENTITYTYPE#`` row anywhere: the page falls back to the generic screen,
        which is a designed state rather than an error."""
        _publish_active(_TENANT)  # note: no _seed_type
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="relationship", name="x")]),
            lambda_context,
        )

        row = _flags(_TENANT)
        assert [f["kind"] for f in row["flags"]] == ["type-removed"]
        assert row["needs_attention"] is True

    def test_a_tenant_view_of_a_PLATFORM_type_is_not_reported_typeless(
        self, tables, lambda_context
    ):
        """The projection falls back through SYSTEM the way the resolver does — otherwise
        every tenant view of a shipped type would be flagged as removed."""
        _seed_type("SYSTEM")
        _publish_active(_TENANT)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="relationship", name="x")]),
            lambda_context,
        )
        assert _flags(_TENANT)["flags"] == []

    def test_a_DEPRECATED_type_is_flagged_as_deprecated_not_removed(self, tables, lambda_context):
        """The distinction the AC asks for, and the only path that can make it.

        ``project_schema_types`` deletes the ``ENTITYTYPE#`` row for BOTH ``BlockDeprecated``
        and ``BlockArchived``, so the projection cannot tell them apart — an absent row
        alone is only ever "removed". The EVENT can, and this is the composition that
        carries its knowledge through: the event says what an absence MEANS, the projection
        says which type is absent.

        The state matters to a reader: deprecated still resolves during the grace period,
        so the view is not broken yet and the message says as much.
        """
        _publish_active(_TENANT)  # no _seed_type: the other worker already deleted the row
        _run(_sqs([_schema_event("BlockDeprecated")]), lambda_context)

        row = _flags(_TENANT)
        assert [f["kind"] for f in row["flags"]] == ["type-deprecated"]
        assert "deprecated" in row["flags"][0]["message"]
        assert row["needs_attention"] is True

    def test_an_ARCHIVED_type_is_flagged_as_removed(self, tables, lambda_context):
        _publish_active(_TENANT)
        _run(_sqs([_schema_event("BlockArchived")]), lambda_context)
        assert [f["kind"] for f in _flags(_TENANT)["flags"]] == ["type-removed"]

    def test_a_deprecation_does_not_accuse_the_types_that_still_exist(self, tables, lambda_context):
        """The mass-false-flag this composition exists to avoid.

        ``BlockDeprecated`` carries no scope and no slug, so it fans out to the whole
        partition — and the state it asserts is about ONE schema. An earlier design passed
        the state as an OVERRIDE, which would have reported every type in the tenant as
        deprecated on the strength of one event; the workaround was to drop the assertion
        entirely, which made the deprecated flag unreachable in every code path.

        Presence WINS over the assertion, so both hold at once: the type whose row the
        other worker deleted is flagged, and the ones that still have rows are not.
        """
        _seed_type(_TENANT, "location", schema_id="sch-location")
        _publish_active(_TENANT, "person")  # row gone — this is the deprecated one
        _publish_active(_TENANT, "location")  # row present

        _run(_sqs([_schema_event("BlockDeprecated")]), lambda_context)

        assert [f["kind"] for f in _flags(_TENANT, "person")["flags"]] == ["type-deprecated"]
        assert _flags(_TENANT, "location")["flags"] == []

    def test_a_projection_READ_FAILURE_does_not_report_the_type_as_removed(
        self, tables, lambda_context, monkeypatch
    ):
        """The never-false-flag rule at its most consequential.

        "The type is gone" is the strongest thing this plane can say about a view. Saying
        it because DynamoDB was briefly unavailable would be the rule broken in its worst
        direction, so an unreadable projection is an unknown and accuses nobody.
        """
        import workers.revalidate_views.revalidate as core

        _publish_active(_TENANT)

        def _boom(*_args, **_kwargs):
            raise RuntimeError("dynamo is having a moment")

        monkeypatch.setattr(core._entities, "list_entity_types", _boom)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="relationship", name="x")]),
            lambda_context,
        )

        assert [f["kind"] for f in _flags(_TENANT)["flags"]] == []

    def test_a_read_failure_beats_the_events_assertion_too(
        self, tables, lambda_context, monkeypatch
    ):
        """Even a ``BlockDeprecated`` must not flag on an unreadable projection: the event
        supplies the MEANING of an absence, and an outage is not an absence."""
        import workers.revalidate_views.revalidate as core

        _publish_active(_TENANT)
        monkeypatch.setattr(
            core._entities,
            "list_entity_types",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")),
        )
        _run(_sqs([_schema_event("BlockDeprecated")]), lambda_context)
        assert _flags(_TENANT)["flags"] == []


# ---------------------------------------------------------------------------
# The workflow projection, and the missing-workflow flag
# ---------------------------------------------------------------------------


def _workflow_row(workflow_id="wf-1", tenant=_TENANT):
    """The stored LIVE row, read straight from the table.

    Read directly rather than through a repository accessor because that is what these
    two assertions are actually about — the merge semantics of what got WRITTEN. Adding a
    list method to the repository so a test could see it would put a production accessor
    in the codebase with no production caller.
    """
    return (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(_ENTITIES_TABLE)
        .get_item(Key={"PK": f"TENANT#{tenant}", "SK": f"WORKFLOW#{workflow_id}"})
        .get("Item")
    )


class TestTheWorkerMaintainsTheWorkflowProjection:
    def test_a_created_workflow_is_projected(self, tables, lambda_context):
        _run(_sqs([_pipeline_event("PipelineCreated", name="Rebuild proxies")]), lambda_context)
        repo = _entities_repo()
        # The LIVE row read directly — `has_any_live_workflow` was removed with the
        # `runWorkflow` capability that was its only production caller, and the row is what
        # these assertions were always about.
        assert _workflow_row() is not None
        assert repo.workflow_tombstones(_TENANT, ["wf-1"]) == []
        assert _workflow_row()["name"] == "Rebuild proxies"

    def test_a_deployed_workflow_records_deployment(self, tables, lambda_context):
        _run(_sqs([_pipeline_event("PipelineDeployed", pipeline_name="Rebuild")]), lambda_context)
        assert _workflow_row() is not None
        assert _workflow_row()["deployed"] is True

    def test_a_LATER_less_informative_event_does_not_un_deploy_it(self, tables, lambda_context):
        """Out-of-order delivery is ordinary, and ``PipelineUpdated`` says nothing about
        deployment. A put would have overwritten ``deployed: true`` with nothing."""
        _run(_sqs([_pipeline_event("PipelineDeployed", pipeline_name="Rebuild")]), lambda_context)
        _run(_sqs([_pipeline_event("PipelineUpdated")]), lambda_context)

        row = _workflow_row()
        assert row["deployed"] is True
        assert row["name"] == "Rebuild"

    def test_a_deleted_workflow_becomes_a_TOMBSTONE_not_just_an_absence(
        self, tables, lambda_context
    ):
        """The central move of the design.

        A plain row delete would make "deleted" and "never heard of it" the same
        observation — and on a projection with no backfill the second is the common case,
        so nothing could ever be concluded from an absence. The tombstone is the positive
        evidence that makes the deleted-workflow flag sound.
        """
        _run(_sqs([_pipeline_event("PipelineCreated", name="Rebuild")]), lambda_context)
        _run(_sqs([_pipeline_event("PipelineDeleted")]), lambda_context)

        repo = _entities_repo()
        assert _workflow_row() is None
        assert [r["workflow_id"] for r in repo.workflow_tombstones(_TENANT, ["wf-1"])] == ["wf-1"]

    def test_a_repeat_delete_is_a_no_op(self, tables, lambda_context):
        """Id-keyed, so re-delivery cannot fail a batch."""
        _run(
            _sqs([_pipeline_event("PipelineDeleted"), _pipeline_event("PipelineDeleted")]),
            lambda_context,
        )
        repo = _entities_repo()
        assert _workflow_row() is None
        assert len(repo.workflow_tombstones(_TENANT, ["wf-1"])) == 1

    def test_recreating_a_deleted_id_CLEARS_its_tombstone(self, tables, lambda_context):
        """Existence is the newer fact, so it wins.

        Ids get reused, and a delete can overtake a create. A row that was both live and
        tombstoned would let the drift plane flag a workflow that exists — the false
        accusation this whole plane is built to avoid.
        """
        _run(_sqs([_pipeline_event("PipelineDeleted")]), lambda_context)
        _run(_sqs([_pipeline_event("PipelineCreated", name="Rebuild")]), lambda_context)

        repo = _entities_repo()
        assert _workflow_row() is not None
        assert repo.workflow_tombstones(_TENANT, ["wf-1"]) == []

    def test_a_tenants_tombstone_is_not_another_tenants(self, tables, lambda_context):
        _run(_sqs([_pipeline_event("PipelineDeleted")]), lambda_context)
        assert _entities_repo().workflow_tombstones("tenant-b", ["wf-1"]) == []


class TestADeletedWorkflowFlagsTheView:
    def _publish_with_action(self, workflow_id="wf-1"):
        _seed_type(_TENANT)
        _publish_active(
            _TENANT,
            definition=_definition(
                actions=[
                    {
                        "placement": "header",
                        "actionType": "workflow-trigger",
                        "workflowId": workflow_id,
                    }
                ]
            ),
        )

    def test_a_projection_that_knows_nothing_flags_nothing(self, tables, lambda_context):
        """The day-one guard, and it is now structural rather than gated.

        The check is an intersection with what is known DELETED, so a projection holding
        no tombstones cannot accuse anybody — there is no state of the table in which a
        pre-existing workflow gets flagged.
        """
        self._publish_with_action()
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert [f["kind"] for f in _flags(_TENANT)["flags"]] == []

    def test_a_TOMBSTONED_bound_workflow_flags_the_view(self, tables, lambda_context):
        self._publish_with_action()
        _entities_repo().tombstone_workflow(_TENANT, "wf-1", now="2026-08-14T00:00:00Z")

        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        flags = _flags(_TENANT)["flags"]
        assert [f["kind"] for f in flags] == ["workflow-missing"]
        assert flags[0]["count"] == 1

    def test_a_tombstone_for_an_UNBOUND_workflow_flags_nothing(self, tables, lambda_context):
        """Deleting a pipeline this view does not reference is not this view's problem."""
        self._publish_with_action()
        _entities_repo().tombstone_workflow(_TENANT, "wf-other", now="2026-08-14T00:00:00Z")

        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert _flags(_TENANT)["flags"] == []

    def test_a_live_workflow_flags_nothing(self, tables, lambda_context):
        self._publish_with_action()
        _entities_repo().upsert_workflow(_TENANT, {"workflow_id": "wf-1"})

        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert _flags(_TENANT)["flags"] == []

    def test_DELETING_a_workflow_re_checks_the_partition_and_flags_it(self, tables, lambda_context):
        """The deleted-workflow transition, end to end and with nothing pre-seeded.

        This is the row the completeness marker made impossible: the delete event is the
        only fact needed, so a tenant whose pipelines all predate this worker still gets
        the flag when one of them is deleted.
        """
        self._publish_with_action()
        _run(_sqs([_pipeline_event("PipelineDeleted")]), lambda_context)

        row = _flags(_TENANT)
        assert [f["kind"] for f in row["flags"]] == ["workflow-missing"]
        assert row["trigger"] == "PipelineDeleted"

    def test_re_creating_the_workflow_clears_the_flag_on_the_next_check(
        self, tables, lambda_context
    ):
        """The flag has to be removable, or a resolved problem is a permanent one."""
        self._publish_with_action()
        _run(_sqs([_pipeline_event("PipelineDeleted")]), lambda_context)
        assert _flags(_TENANT)["needs_attention"] is True

        _run(_sqs([_pipeline_event("PipelineCreated", name="Rebuild")]), lambda_context)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert _flags(_TENANT)["flags"] == []

    def test_a_view_binding_NO_workflow_costs_no_tombstone_read(
        self, tables, lambda_context, monkeypatch
    ):
        """The common case pays nothing. Every published view would otherwise make a point
        read per check for a question its body never asks."""
        import workers.revalidate_views.revalidate as core

        called: list[tuple] = []
        monkeypatch.setattr(
            core._entities,
            "workflow_tombstones",
            lambda *a, **k: called.append((a, k)) or [],
        )
        _seed_type(_TENANT)
        _publish_active(_TENANT)  # no actions
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert called == []

    def test_a_tombstone_READ_FAILURE_accuses_nobody(self, tables, lambda_context, monkeypatch):
        """Same posture as the type-state read: an unavailable table is an unknown."""
        import workers.revalidate_views.revalidate as core

        self._publish_with_action()
        monkeypatch.setattr(
            core._entities,
            "workflow_tombstones",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")),
        )
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )
        assert _flags(_TENANT)["flags"] == []

    def test_a_PLATFORM_seed_is_not_checked_against_the_SYSTEM_partition(
        self, tables, lambda_context
    ):
        """Workflows are projected per tenant and SYSTEM has none of its own.

        Checking a platform seed's bound ids there would report every one of them as
        deleted — a mass false flag on exactly the views no tenant admin can fix. So the
        check is skipped, which is a stated gap rather than a silent pass.
        """
        _seed_type("SYSTEM")
        _publish_active(
            "SYSTEM",
            scope="platform",
            definition={
                **_definition(),
                "scope": "platform",
                "actions": [
                    {
                        "placement": "header",
                        "actionType": "workflow-trigger",
                        "workflowId": "wf-nowhere",
                    }
                ],
            },
        )
        _run(
            _sqs(
                [
                    {
                        **_schema_event("BlockVersionPublished", scope="entity", name="person"),
                        "detail": {
                            "tenant_id": "SYSTEM",
                            "block_id": "sch-person",
                            "scope": "entity",
                            "namespace": "entity.person",
                        },
                    }
                ]
            ),
            lambda_context,
        )
        assert [f["kind"] for f in _flags("SYSTEM")["flags"]] == []

    def test_CREATING_a_workflow_does_not_re_check_anything(self, tables, lambda_context):
        """A created workflow can only ever RESOLVE a flag, and the sweep will clear it.

        Re-checking every view on every pipeline save would make one of the platform's
        busiest events the most expensive one here, to remove a flag nobody is looking at.
        """
        self._publish_with_action()
        _run(_sqs([_pipeline_event("PipelineCreated", name="Rebuild")]), lambda_context)
        assert _flags(_TENANT) is None


# ---------------------------------------------------------------------------
# A platform seed's drift is informational on the tenant surface
# ---------------------------------------------------------------------------


class TestUncheckedIsNotDrift:
    """The metric split, found by deploying.

    On a platform seed every flag is recorded at ``info`` severity — a tenant admin cannot
    fix a platform view — so the platform-drift METRIC is the only thing anybody sees. When
    a missing IAM grant made every schema resolve fail, every view was written ``unchecked``
    and that metric fired: an operator paged with "a platform-scope entity view failed
    revalidation" when nothing had been validated at all.
    """

    def test_a_view_that_could_not_be_checked_is_not_reported_as_platform_drift(self):
        from domain.view_drift import FLAG_UNCHECKED, SEVERITY_INFO, ViewFlag
        from workers.revalidate_views.revalidate import _is_drift

        unchecked = [ViewFlag(kind=FLAG_UNCHECKED, severity=SEVERITY_INFO, message="m")]
        assert _is_drift(unchecked) is False

    def test_a_real_finding_alongside_it_still_IS_drift(self):
        """The mixed row is the common one — an unresolvable field set does not silence the
        rules that need no field set, so a genuine defect must still reach the ops plane."""
        from domain.view_drift import (
            FLAG_STALE_BINDINGS,
            FLAG_UNCHECKED,
            SEVERITY_INFO,
            ViewFlag,
        )
        from workers.revalidate_views.revalidate import _is_drift

        mixed = [
            ViewFlag(kind=FLAG_STALE_BINDINGS, severity=SEVERITY_INFO, message="m", count=1),
            ViewFlag(kind=FLAG_UNCHECKED, severity=SEVERITY_INFO, message="m"),
        ]
        assert _is_drift(mixed) is True

    def test_a_clean_view_is_not_drift(self):
        from workers.revalidate_views.revalidate import _is_drift

        assert _is_drift([]) is False

    def test_a_PLATFORM_seed_is_excluded_from_the_unchecked_RATE(
        self, tables, lambda_context, monkeypatch
    ):
        """Both halves of the rate exclude platform scope, or the ratio means nothing.

        A platform seed's field set is unresolvable by construction — the Schema resolve
        route is tenant-scoped and the authorizer rejects the SYSTEM partition as a tenant
        (filed) — so a shipped seed is ALWAYS unchecked. Counting it in the numerator puts
        the alarm at 100% on every fresh deployment; counting it only in the denominator
        makes a deployment whose every tenant view is unresolvable read as a third and never
        fire. Observed on a dev environment, where the only two views are platform seeds.
        """
        import workers.revalidate_views.revalidate as core

        emitted: list[str] = []
        monkeypatch.setattr(
            core.metrics,
            "add_metric",
            lambda *, name, unit, value: emitted.append(name),  # noqa: ARG005
        )
        monkeypatch.setattr(core, "_observed_type_state", lambda *_a, **_k: "present")

        core._report(
            entity_type_id="person",
            partition_tenant_id="SYSTEM",
            scope="platform",
            flags=[],
            findings_count=0,
            field_set_resolved=False,
            trigger="t",
        )
        assert core.METRIC_VIEWS_UNCHECKED not in emitted
        assert core.METRIC_TENANT_VIEWS_CHECKED not in emitted
        # The all-scope throughput counter still fires, so liveness is unaffected.
        assert core.METRIC_VIEWS_CHECKED in emitted

    def test_a_TENANT_view_feeds_both_halves(self, tables, lambda_context, monkeypatch):
        """The positive control: the rate has to be computable for the scope it is about."""
        import workers.revalidate_views.revalidate as core

        emitted: list[str] = []
        monkeypatch.setattr(
            core.metrics,
            "add_metric",
            lambda *, name, unit, value: emitted.append(name),  # noqa: ARG005
        )

        core._report(
            entity_type_id="person",
            partition_tenant_id=_TENANT,
            scope="tenant",
            flags=[],
            findings_count=0,
            field_set_resolved=False,
            trigger="t",
        )
        assert core.METRIC_VIEWS_UNCHECKED in emitted
        assert core.METRIC_TENANT_VIEWS_CHECKED in emitted


class TestPlatformFindingsAreInformationalForTenants:
    def test_the_same_defect_is_info_on_a_SYSTEM_partition_view(self, tables, lambda_context):
        """A tenant admin cannot edit a platform seed, so an attention flag there would be
        an alarm with no action behind it. The ops plane is where it is raised instead."""
        _seed_type("SYSTEM")
        _publish_active(
            "SYSTEM",
            scope="platform",
            definition={
                **_definition(),
                "scope": "platform",
                "sections": [{"id": "help", "component": "help-block", "helpText": {"body": "h"}}],
            },
        )
        _run(
            _sqs(
                [
                    {
                        **_schema_event("BlockVersionPublished", scope="entity", name="person"),
                        "detail": {
                            "tenant_id": "SYSTEM",
                            "block_id": "sch-person",
                            "scope": "entity",
                            "namespace": "entity.person",
                        },
                    }
                ]
            ),
            lambda_context,
        )

        row = _flags("SYSTEM")
        assert [f["kind"] for f in row["flags"]] == ["stale-bindings"]
        assert [f["severity"] for f in row["flags"]] == ["info"]
        assert row["needs_attention"] is False


# ---------------------------------------------------------------------------
# Failure posture
# ---------------------------------------------------------------------------


class TestFailurePosture:
    def test_a_RELEVANT_event_missing_its_tenant_id_fails_only_that_record(
        self, tables, lambda_context
    ):
        """An event this plane WOULD act on but cannot route is a real lost invalidation,
        so it raises and reaches the DLQ.

        The scope matters to the assertion: this record names ``scope: entity``, so it is
        one the plane cares about. An irrelevant event with no tenant is dropped quietly
        instead — see the ordering test below, which pins that they are different.

        Asserted in a MIXED batch, which is the production shape and the only one that
        exercises ``report_batch_item_failures``: when every record fails, Powertools
        raises ``BatchProcessingError`` instead of returning a partial response, so an
        all-bad batch would prove nothing about the partial path.
        """
        _seed_type(_TENANT)
        _publish_active(_TENANT)
        response = _run(
            _sqs(
                [
                    {
                        "id": "evt-bad",
                        "detail-type": "BlockVersionPublished",
                        "detail": {"scope": "entity", "namespace": "entity.person"},
                    },
                    _schema_event("BlockVersionPublished", scope="entity", name="person"),
                ]
            ),
            lambda_context,
        )

        assert response["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]
        # The healthy record in the same batch still did its work.
        assert _flags(_TENANT) is not None

    def test_one_poison_view_does_not_stop_the_others(self, tables, lambda_context, monkeypatch):
        """Per-VIEW isolation, not per-record.

        A definition this plane cannot read is a property of that one document. Failing the
        batch on it would leave every other view in the partition unchecked for as long as
        the poison row exists.
        """
        import workers.revalidate_views.revalidate as core

        _seed_type(_TENANT, "person")
        _seed_type(_TENANT, "location", schema_id="sch-location")
        _publish_active(_TENANT, "person")
        _publish_active(_TENANT, "location")

        original = core.publish_gate_findings

        def _selective(definition, inputs=None):
            if (definition or {}).get("entityTypeId") == "person":
                raise RuntimeError("cannot read this one")
            return original(definition, inputs)

        monkeypatch.setattr(core, "publish_gate_findings", _selective)

        response = _run(
            _sqs([_schema_event("BlockVersionPublished", scope="relationship", name="x")]),
            lambda_context,
        )

        assert response["batchItemFailures"] == []
        assert _flags(_TENANT, "location") is not None
        # And the failing one keeps whatever it had — nothing, here — rather than a row
        # asserting a check that did not happen.
        assert _flags(_TENANT, "person") is None

    def test_an_INFRASTRUCTURE_failure_is_NOT_isolated(self, tables, lambda_context, monkeypatch):
        """The other half of the isolation policy, and the one that was missing.

        A failed FLAGS write is not a property of one document — every other view in the
        batch will fail the same way. Swallowing it per view would let the batch report
        success, delete the events, and leave the drift plane silently not updating: the
        exact failure a DLQ exists for.
        """
        import workers.revalidate_views.revalidate as core
        from botocore.exceptions import ClientError

        _seed_type(_TENANT)
        _publish_active(_TENANT)

        def _throttled(*_a, **_k):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "slow"}},
                "PutItem",
            )

        monkeypatch.setattr(core._views, "put_flags", _throttled)
        response = _run(
            _sqs(
                [
                    _schema_event("BlockVersionPublished", scope="entity", name="person"),
                    {"id": "e", "detail-type": "SomethingElse", "detail": {"tenant_id": _TENANT}},
                ]
            ),
            lambda_context,
        )
        assert response["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]

    def test_the_two_failure_classes_are_told_apart_by_one_shared_predicate(self):
        """Both entry points ask the same question, so a sweep cannot swallow what the
        worker escalates. A document-shaped error is isolated; an AWS error is not."""
        from botocore.exceptions import ClientError, EndpointConnectionError
        from workers.revalidate_views.revalidate import is_infrastructure_failure

        assert is_infrastructure_failure(TypeError("bad definition shape")) is False
        assert is_infrastructure_failure(KeyError("missing key")) is False
        assert is_infrastructure_failure(EndpointConnectionError(endpoint_url="x")) is True
        assert (
            is_infrastructure_failure(
                ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "PutItem")
            )
            is True
        )

    def test_an_unmodelled_event_is_ignored_rather_than_retried(self, tables, lambda_context):
        response = _run(
            _sqs([{"id": "e", "detail-type": "SomethingElse", "detail": {"tenant_id": _TENANT}}]),
            lambda_context,
        )
        assert response["batchItemFailures"] == []

    def test_an_event_this_plane_does_not_care_about_is_dropped_BEFORE_the_tenant_check(
        self, tables, lambda_context
    ):
        """Order of the two guards, pinned.

        A ``collection``-scoped publish invalidates nothing a view binds, and some of those
        events legitimately carry no tenant. Asserting the tenant first would DLQ a steady
        stream of records this plane has already decided are irrelevant.
        """
        response = _run(
            _sqs(
                [
                    {
                        "id": "evt-collection",
                        "detail-type": "BlockVersionPublished",
                        "detail": {"scope": "collection", "name": "album"},
                    }
                ]
            ),
            lambda_context,
        )
        assert response["batchItemFailures"] == []


class TestUncheckedIsNotACleanBillOfHealth:
    """The never-false-flag rule, from the drift plane's side.

    A type whose compiled artifact cannot be resolved gets NO field-level judgement — the
    validator skips every binding rule rather than accusing one. The consequence is that
    "no findings" on such a view means "not checked", and the row has to say so or an
    unresolvable type would read as a clean one forever.
    """

    @pytest.fixture(autouse=True)
    def unresolvable(self, monkeypatch):
        """Undo the file-wide fixture: nothing resolves, exactly as on a Lambda with no
        reachable Schema Service."""
        import infra.semantic_resolution as resolution

        monkeypatch.setattr(resolution, "_field_sets", lambda *_a, **_k: {})

    def test_it_flags_unchecked_rather_than_clean(self, tables, lambda_context):
        _seed_type(_TENANT)
        _publish_active(_TENANT)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        row = _flags(_TENANT)
        assert [f["kind"] for f in row["flags"]] == ["unchecked"]
        assert row["field_set_resolved"] is False

    def test_unchecked_is_never_the_admins_problem(self, tables, lambda_context):
        """Informational, so an ungoverned type does not sit in the needs-attention bucket
        permanently — which would train an admin to ignore the bucket."""
        _seed_type(_TENANT)
        _publish_active(_TENANT)
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        row = _flags(_TENANT)
        assert [f["severity"] for f in row["flags"]] == ["info"]
        assert row["needs_attention"] is False

    def test_it_does_NOT_accuse_a_binding_it_could_not_check(self, tables, lambda_context):
        """A title binding naming a field nothing resolves must not be flagged.

        With a field set in hand this exact body trips ``ENTITYVIEW-026``; without one it
        must be silent, and that asymmetry is the rule.
        """
        _seed_type(_TENANT)
        _publish_active(
            _TENANT, definition=_definition(header={"titleBinding": "notAFieldAnywhere"})
        )
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        row = _flags(_TENANT)
        assert row["findings"] == []
        assert [f["kind"] for f in row["flags"]] == ["unchecked"]

    def test_and_with_a_field_set_the_same_body_IS_flagged(
        self, tables, lambda_context, monkeypatch
    ):
        """The positive control that makes the row above mean something."""
        import infra.semantic_resolution as resolution
        from domain.view_semantics import FieldSet

        monkeypatch.setattr(
            resolution,
            "_field_sets",
            lambda _t, entity_type_id: {entity_type_id: FieldSet(names=frozenset({"name"}))},
        )
        _seed_type(_TENANT)
        _publish_active(
            _TENANT, definition=_definition(header={"titleBinding": "notAFieldAnywhere"})
        )
        _run(
            _sqs([_schema_event("BlockVersionPublished", scope="entity", name="person")]),
            lambda_context,
        )

        row = _flags(_TENANT)
        assert {f["code"] for f in row["findings"]} == {"ENTITYVIEW-026"}
        assert [f["kind"] for f in row["flags"]] == ["stale-bindings"]
        assert row["field_set_resolved"] is True
