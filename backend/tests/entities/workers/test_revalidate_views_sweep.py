"""The scheduled reconciliation sweep — the backstop, over a moto table.

The event-driven worker is correct and LOSSY: events get dropped, a Lambda gets throttled
past its retries, a queue gets purged. A view whose event went missing keeps a FLAGS row
saying "clean" with a timestamp nobody reads, and nothing else in this design would ever
notice. That is what these rows are about.

Two jobs, plus the one thing the sweep has to get right before either of them can matter:

0. **discover which partitions to sweep**, from the table rather than from configuration.
   The first version took a declared list off the EventBridge Input, the rule declared only
   ``SYSTEM``, and the backstop therefore covered zero tenant views — a mechanism whose
   whole purpose is finding views nobody is watching, structurally unable to see any of
   them. ``TestItDiscoversItsOwnPartitions`` is the regression fence.
1. revalidate every published view in every partition it found;
2. verify platform-seed presence (hydration-gap detection).

The workflow projection is no longer reconciled here — it records deletions as tombstones,
which need no periodic promotion. See `domain/workflow_projection.py`.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

_TENANT = "tenant-a"
_TABLE = "test-entity-views-table"
_ENTITIES_TABLE = "test-entities-table"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    # Obvious test values, not a copy of the deployed identity — see the same fixture in
    # `test_revalidate_views_handler.py`. The real namespace and `service` dimension are a
    # property of the stack and are pinned in the infra suite.
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "unit-test-service")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "UnitTest/Namespace")
    monkeypatch.setenv("ENTITY_VIEWS_TABLE_NAME", _TABLE)
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", _ENTITIES_TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", _ENTITIES_TABLE)


@pytest.fixture(autouse=True)
def resolvable_field_set(monkeypatch):
    """See the same fixture in `test_revalidate_views_handler.py` — without it every row
    here would additionally collect the ``unchecked`` flag from an unreachable Schema
    Service, which is real behaviour and not what these rows are about."""
    import infra.semantic_resolution as resolution
    from domain.view_semantics import FieldSet

    monkeypatch.setattr(
        resolution,
        "_field_sets",
        lambda _t, entity_type_id: (
            {entity_type_id: FieldSet(names=frozenset({"name"}), types={"name": "string"})}
            if entity_type_id
            else {}
        ),
    )


@pytest.fixture
def tables():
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


def _views_repo():
    from infra.views_repository import ViewsRepository

    return ViewsRepository()


def _entities_repo():
    from infra.repositories import EntityRepository

    return EntityRepository()


def _definition(entity_type_id="person", *, sections=None):
    return {
        "schemaVersion": "1",
        "entityTypeId": entity_type_id,
        "scope": "tenant",
        "header": {"titleBinding": "name"},
        "sections": sections
        if sections is not None
        else [{"id": "meta", "component": "metadata-table", "bindings": {"namespace": "ns"}}],
    }


def _publish_active(partition, entity_type_id="person", *, definition=None, scope="tenant"):
    from domain.view_definitions import build_active_row

    _views_repo().put_active(
        partition,
        entity_type_id,
        build_active_row(
            entity_type_id=entity_type_id,
            scope=scope,
            definition=definition or _definition(entity_type_id),
            version=1,
            published_by="installer",
            published_at="2026-08-14T00:00:00Z",
        ),
    )


def _put_draft(partition, entity_type_id="person"):
    from domain.view_definitions import build_draft_row

    _views_repo().put_draft(
        partition,
        entity_type_id,
        build_draft_row(
            entity_type_id=entity_type_id,
            scope="tenant",
            definition=_definition(entity_type_id),
            revision=1,
            actor="user-1",
            now="2026-08-14T00:00:00Z",
        ),
        expected_revision=None,
    )


def _seed_type(partition, entity_type_id="person"):
    _entities_repo().upsert_entity_type(
        partition, f"sch-{entity_type_id}", slug=entity_type_id, display_name=entity_type_id
    )


def _sweep(event, lambda_context):
    from workers.revalidate_views.sweep import handler

    return handler(event, lambda_context)


def _flags(partition, entity_type_id="person"):
    return _views_repo().get_flags(partition, entity_type_id)


# ---------------------------------------------------------------------------
# Job 0 — discovery. The fix that made the backstop able to back anything up.
# ---------------------------------------------------------------------------


class TestItDiscoversItsOwnPartitions:
    def test_it_sweeps_a_tenant_NOBODY_declared(self, tables, lambda_context):
        """The regression fence, and the whole point of the AC's backstop clause.

        A tenant publishes a view. No configuration mentions that tenant, no event is
        pending, and nothing has ever asked for its views to be checked. The sweep has to
        find it anyway — that is what "backstop" means. The declared-list design failed
        exactly here, silently, on every deployment.
        """
        _seed_type(_TENANT)
        _publish_active(_TENANT)

        result = _sweep({}, lambda_context)

        assert _TENANT in result["partitions"]
        assert result["viewsChecked"] == 1
        assert _flags(_TENANT) is not None

    def test_it_finds_EVERY_tenant_with_a_published_view(self, tables, lambda_context):
        for tenant in ("tenant-a", "tenant-b", "tenant-c"):
            _seed_type(tenant)
            _publish_active(tenant)

        result = _sweep({}, lambda_context)

        assert result["partitions"] == ["SYSTEM", "tenant-a", "tenant-b", "tenant-c"]
        assert result["viewsChecked"] == 3

    def test_SYSTEM_is_swept_even_when_it_holds_nothing(self, tables, lambda_context):
        """Unconditional, because nobody else will ever ask for the platform seeds.

        No tenant admin can see a platform view, so a drifted seed has no other route to
        anyone's attention. Including it also means a failed discovery scan still sweeps
        something rather than nothing.
        """
        assert _sweep({}, lambda_context)["partitions"] == ["SYSTEM"]

    def test_SYSTEM_is_not_duplicated_when_discovery_also_finds_it(self, tables, lambda_context):
        _seed_type("SYSTEM")
        _publish_active("SYSTEM", scope="platform")
        result = _sweep({}, lambda_context)
        assert result["partitions"] == ["SYSTEM"]
        assert result["viewsChecked"] == 1

    def test_a_partition_with_only_a_DRAFT_is_not_swept(self, tables, lambda_context):
        """Discovery keys on ACTIVE rows, matching what the sweep re-checks.

        A draft is re-validated on every save by the semantic gate, and one mid-composition
        legitimately fails the publish-only rules — so a tenant that has never published is
        not a partition with anything to back up.
        """
        _seed_type(_TENANT)
        _put_draft(_TENANT)

        result = _sweep({}, lambda_context)

        assert result["partitions"] == ["SYSTEM"]
        assert result["viewsChecked"] == 0

    def test_a_partition_list_in_the_event_is_IGNORED(self, tables, lambda_context):
        """The old input is not honoured, so a stale schedule cannot narrow the sweep.

        Leaving it wired would let a leftover payload from a previous deployment silently
        reintroduce the bug this design removed.
        """
        _seed_type(_TENANT)
        _publish_active(_TENANT)

        result = _sweep({"partitions": ["tenant-nonexistent"]}, lambda_context)

        assert result["partitions"] == ["SYSTEM", _TENANT]

    def test_a_failed_discovery_still_sweeps_SYSTEM_and_COUNTS_the_failure(
        self, tables, lambda_context, monkeypatch
    ):
        """Failing open, but not silently.

        Reporting SYSTEM alone with no signal is indistinguishable from a deployment that
        has no tenant views yet — which is the confusion the discovery change exists to
        remove, so the failure is counted where an alarm can see it.
        """
        import workers.revalidate_views.sweep as sweep_mod

        _seed_type(_TENANT)
        _publish_active(_TENANT)
        monkeypatch.setattr(
            sweep_mod._views,
            "list_active_view_partitions",
            lambda *_a: (_ for _ in ()).throw(RuntimeError("scan failed")),
        )

        result = _sweep({}, lambda_context)

        assert result["partitions"] == ["SYSTEM"]
        assert result["failures"] == 1


# ---------------------------------------------------------------------------
# Job 1 — the backstop itself
# ---------------------------------------------------------------------------


class TestItReChecksEveryPublishedView:
    def test_it_writes_a_flags_row_for_each(self, tables, lambda_context):
        _seed_type(_TENANT, "person")
        _seed_type(_TENANT, "location")
        _publish_active(_TENANT, "person")
        _publish_active(_TENANT, "location")

        result = _sweep({}, lambda_context)

        assert result["viewsChecked"] == 2
        for entity_type_id in ("person", "location"):
            row = _flags(_TENANT, entity_type_id)
            assert row is not None
            assert row["trigger"] == "reconciliation-sweep"
            assert row["checked_by"] == "reconciliation-sweep"

    def test_it_finds_what_a_MISSED_event_would_have_left_stale(self, tables, lambda_context):
        """The reason the sweep exists, stated as a test.

        The view is broken and no event ever arrived about it. Without the sweep this row
        would say nothing forever; with it, the defect surfaces on the next cycle.
        """
        _seed_type(_TENANT)
        _publish_active(
            _TENANT,
            definition=_definition(
                sections=[{"id": "help", "component": "help-block", "helpText": {"body": "h"}}]
            ),
        )
        assert _flags(_TENANT) is None

        _sweep({}, lambda_context)

        row = _flags(_TENANT)
        assert [f["kind"] for f in row["flags"]] == ["stale-bindings"]
        assert row["needs_attention"] is True

    def test_it_CLEARS_a_flag_whose_cause_was_fixed(self, tables, lambda_context):
        """The other direction, which matters just as much: a row nobody re-checks is a
        permanent accusation."""
        _seed_type(_TENANT)
        _publish_active(
            _TENANT,
            definition=_definition(
                sections=[{"id": "help", "component": "help-block", "helpText": {"body": "h"}}]
            ),
        )
        _sweep({}, lambda_context)
        assert _flags(_TENANT)["needs_attention"] is True

        _publish_active(_TENANT, definition=_definition())
        _sweep({}, lambda_context)
        assert _flags(_TENANT)["flags"] == []

    def test_it_cannot_tell_deprecated_from_removed_and_does_not_pretend_to(
        self, tables, lambda_context
    ):
        """The sweep has no event, so the distinction is genuinely unavailable to it.

        An absent projection row is reported as the WEAKER claim (``type-removed``), which
        is the safe direction: "pages fall back" is true of a deprecated-and-deleted type
        too. The event-driven path is where the distinction lives.
        """
        _publish_active(_TENANT)  # no type projection row at all
        _sweep({}, lambda_context)
        assert [f["kind"] for f in _flags(_TENANT)["flags"]] == ["type-removed"]

    def test_it_flags_a_view_bound_to_a_TOMBSTONED_workflow(self, tables, lambda_context):
        """The backstop's half of the deleted-workflow rule: a delete event that never arrived, caught anyway
        — provided the tombstone did arrive. Positive evidence is still required."""
        _seed_type(_TENANT)
        _publish_active(
            _TENANT,
            definition={
                **_definition(),
                "actions": [
                    {"placement": "header", "actionType": "workflow-trigger", "workflowId": "wf-x"}
                ],
            },
        )
        _entities_repo().tombstone_workflow(_TENANT, "wf-x", now="2026-08-14T00:00:00Z")

        _sweep({}, lambda_context)

        assert [f["kind"] for f in _flags(_TENANT)["flags"]] == ["workflow-missing"]

    def test_one_poison_view_does_not_stop_the_sweep(self, tables, lambda_context, monkeypatch):
        import workers.revalidate_views.revalidate as core

        _seed_type(_TENANT, "person")
        _seed_type(_TENANT, "location")
        _publish_active(_TENANT, "person")
        _publish_active(_TENANT, "location")

        original = core.publish_gate_findings

        def _selective(definition, inputs=None):
            if (definition or {}).get("entityTypeId") == "person":
                raise RuntimeError("nope")
            return original(definition, inputs)

        monkeypatch.setattr(core, "publish_gate_findings", _selective)
        result = _sweep({}, lambda_context)

        assert result["viewsChecked"] == 1
        assert result["failures"] == 1
        assert _flags(_TENANT, "location") is not None
        assert _flags(_TENANT, "person") is None

    def test_an_INFRASTRUCTURE_failure_abandons_the_partition_rather_than_looping(
        self, tables, lambda_context, monkeypatch
    ):
        """Same predicate the worker uses, opposite mechanics for the same reason.

        The worker re-raises so the record reaches the DLQ. The sweep has no record to
        return, so it stops walking a partition it is going to fail on for every remaining
        view — logging N identical outages helps nobody, and the next cadence retries.
        """
        import workers.revalidate_views.revalidate as core
        from botocore.exceptions import ClientError

        for slug in ("person", "location", "org"):
            _seed_type(_TENANT, slug)
            _publish_active(_TENANT, slug)

        def _throttled(*_a, **_k):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "s"}},
                "PutItem",
            )

        monkeypatch.setattr(core._views, "put_flags", _throttled)
        result = _sweep({}, lambda_context)

        assert result["viewsChecked"] == 0
        assert result["failures"] == 1  # stopped after the first, not once per view

    def test_an_unreadable_partition_is_skipped_not_fatal(
        self, tables, lambda_context, monkeypatch
    ):
        """A sweep is a whole-fleet job; one partition it cannot list must not cost the
        others their re-check — but it is counted, so failing open is visible."""
        import workers.revalidate_views.sweep as sweep_mod

        _seed_type(_TENANT)
        _publish_active(_TENANT)
        original = sweep_mod._views.list_active_views

        def _selective(partition):
            if partition == "SYSTEM":
                raise RuntimeError("no")
            return original(partition)

        monkeypatch.setattr(sweep_mod._views, "list_active_views", _selective)
        result = _sweep({}, lambda_context)
        assert result["viewsChecked"] == 1
        assert result["failures"] == 1


# ---------------------------------------------------------------------------
# The workflow projection is deliberately NOT reconciled any more
# ---------------------------------------------------------------------------


class TestItNoLongerPromotesTheWorkflowProjection:
    def test_the_sweep_stamps_no_completeness_marker(self, tables, lambda_context):
        """The removed mechanism, fenced.

        A marker stamped from accumulated events could only ever mean "events have been
        flowing since the first sweep", while every consumer read it as "this is the whole
        set" — so a tenant with fifty pre-existing pipelines was recorded as having none,
        and every bound workflow would have been flagged missing. Deletion is recorded as
        positive evidence instead, which needs no promotion.
        """
        _entities_repo().upsert_workflow(_TENANT, {"workflow_id": "wf-1"})
        result = _sweep({}, lambda_context)

        assert "workflowCounts" not in result
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(_ENTITIES_TABLE)
        marker = table.get_item(Key={"PK": f"TENANT#{_TENANT}", "SK": "WORKFLOWSYNC#v1"}).get(
            "Item"
        )
        assert marker is None

    def test_a_live_workflow_row_survives_the_sweep_untouched(self, tables, lambda_context):
        """The sweep no longer writes to the projection at all, so it cannot corrupt it."""
        _entities_repo().upsert_workflow(_TENANT, {"workflow_id": "wf-1", "deployed": True})
        _sweep({}, lambda_context)

        row = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(_ENTITIES_TABLE)
            .get_item(Key={"PK": f"TENANT#{_TENANT}", "SK": "WORKFLOW#wf-1"})["Item"]
        )
        assert row["deployed"] is True


# ---------------------------------------------------------------------------
# Job 2 — hydration-gap detection
# ---------------------------------------------------------------------------


class TestSeedPresenceVerification:
    def test_a_declared_seed_with_no_platform_view_is_reported(self, tables, lambda_context):
        result = _sweep({"expectedSeeds": ["person", "location"]}, lambda_context)
        assert result["seedGaps"] == ["location", "person"]

    def test_a_present_seed_is_not_a_gap(self, tables, lambda_context):
        _seed_type("SYSTEM", "person")
        _publish_active("SYSTEM", "person", scope="platform")
        result = _sweep({"expectedSeeds": ["person", "location"]}, lambda_context)
        assert result["seedGaps"] == ["location"]

    def test_declaring_nothing_reports_nothing(self, tables, lambda_context):
        """A sweep with no declared seed list cannot know what SHOULD be there, and
        inventing an expectation would report every empty account as broken."""
        result = _sweep({}, lambda_context)
        assert result["seedGaps"] == []
        assert result["failures"] == 0

    def test_it_only_looks_in_the_SYSTEM_partition(self, tables, lambda_context):
        """A tenant's own view of ``person`` is not the platform seed, and counting it
        would hide a real hydration gap behind a tenant's own authoring."""
        _seed_type(_TENANT, "person")
        _publish_active(_TENANT, "person")
        assert _sweep({"expectedSeeds": ["person"]}, lambda_context)["seedGaps"] == ["person"]

    def test_a_read_failure_reports_NO_gaps_but_COUNTS_the_failure(
        self, tables, lambda_context, monkeypatch
    ):
        """Failing open in the never-false-flag direction — paging an operator because a
        read blipped is worse than missing one cycle of detection.

        The count is what keeps that honest. Without it "no gaps" and "could not look" are
        the same datapoint, and an operator reading a green dashboard would be reading a
        check that never ran.
        """
        import workers.revalidate_views.sweep as sweep_mod

        monkeypatch.setattr(
            sweep_mod._views,
            "list_active_views",
            lambda *_a: (_ for _ in ()).throw(RuntimeError()),
        )
        result = _sweep({"expectedSeeds": ["person"]}, lambda_context)
        assert result["seedGaps"] == []
        assert result["failures"] >= 1

    def test_remediation_is_NOT_attempted_here(self, tables, lambda_context):
        """Detection only, by design.

        Re-importing a seed is the Templates engine's job and the hydration sweep already
        does it idempotently. A second mechanism here would be a second installer identity
        (the design forbids that) and a second place a seed body could be written from — so the
        gap becomes a metric pointing at the sweep that can actually fix it.
        """
        result = _sweep({"expectedSeeds": ["person"]}, lambda_context)
        assert result["seedGaps"] == ["person"]
        # Nothing was created to close it.
        assert _views_repo().get_active("SYSTEM", "person") is None
