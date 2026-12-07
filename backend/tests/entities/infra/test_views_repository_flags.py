"""The FLAGS carrier accessors and the drift plane's fan-out read.

The first views change reserved ``VIEW#{type}#FLAGS`` and wrote no writer for it, precisely so no later
story would invent a second spelling. These are its accessors, and the rows here pin the
three properties the drift plane depends on:

* a FLAGS row is invisible to the management LIST (it is not a view), and reachable by key;
* a re-check REPLACES a conclusion rather than merging into it;
* ``list_active_views`` returns published views only, and nothing else in the partition.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

_TABLE = "test-entity-views-table"
_TENANT = "tenant-a"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITY_VIEWS_TABLE_NAME", _TABLE)


@pytest.fixture
def repo():
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=_TABLE,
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
        import infra.views_repository as module

        module._dynamodb_resource = None
        module._ll_client = None
        yield module.ViewsRepository()
        module._dynamodb_resource = None
        module._ll_client = None


def _definition(entity_type_id="person"):
    return {
        "schemaVersion": "1",
        "entityTypeId": entity_type_id,
        "scope": "tenant",
        "sections": [{"id": "s", "component": "metadata-table"}],
    }


def _flags_row(entity_type_id="person", **overrides):
    from domain.view_drift import build_flags_row

    base = {
        "entity_type_id": entity_type_id,
        "scope": "tenant",
        "flags": [],
        "findings": [],
        "field_set_resolved": True,
        "checked_version": 1,
        "trigger": "SchemaVersionPublished",
        "checked_by": "event:e1",
        "now": "2026-08-14T00:00:00Z",
    }
    return build_flags_row(**{**base, **overrides})


def _publish(repo, entity_type_id="person", *, version=1, scope="tenant"):
    from domain.view_definitions import build_active_row

    repo.put_active(
        _TENANT,
        entity_type_id,
        build_active_row(
            entity_type_id=entity_type_id,
            scope=scope,
            definition=_definition(entity_type_id),
            version=version,
            published_by="u",
            published_at="2026-08-14T00:00:00Z",
        ),
    )


class TestTheFlagsRowRoundTrips:
    def test_never_checked_reads_as_None(self, repo):
        assert repo.get_flags(_TENANT, "person") is None

    def test_a_written_row_comes_back_whole(self, repo):
        from domain.view_drift import SEVERITY_ATTENTION, ViewFlag

        flag = ViewFlag(kind="stale-bindings", severity=SEVERITY_ATTENTION, message="m", count=2)
        repo.put_flags(_TENANT, _flags_row(flags=[flag]))

        row = repo.get_flags(_TENANT, "person")
        assert row["flags"] == [flag.to_dict()]
        assert row["needs_attention"] is True
        assert row["checked_version"] == 1

    def test_numbers_come_back_as_NUMBERS_not_Decimals(self, repo):
        """DynamoDB has no integer type. Without the read-side conversion a ``count`` would
        serialize as a JSON string through Pydantic, and a surface rendering "2" as text
        cannot compare it to anything."""
        from decimal import Decimal

        from domain.view_drift import SEVERITY_ATTENTION, ViewFlag

        repo.put_flags(
            _TENANT,
            _flags_row(
                flags=[ViewFlag(kind="k", severity=SEVERITY_ATTENTION, message="m", count=3)],
                checked_version=7,
            ),
        )
        row = repo.get_flags(_TENANT, "person")
        assert row["checked_version"] == 7
        assert not isinstance(row["checked_version"], Decimal)
        assert row["flags"][0]["count"] == 3
        assert not isinstance(row["flags"][0]["count"], Decimal)

    def test_a_re_check_REPLACES_rather_than_merges(self, repo):
        """A put, deliberately — the opposite of the workflow projection's merge.

        Every field on this row is one revalidation's conclusion, so a check that no longer
        finds a problem must clear the previous one. Merging would leave a resolved flag on
        the row forever.
        """
        from domain.view_drift import SEVERITY_ATTENTION, ViewFlag

        repo.put_flags(
            _TENANT,
            _flags_row(
                flags=[ViewFlag(kind="stale-bindings", severity=SEVERITY_ATTENTION, message="m")],
                findings=[],
            ),
        )
        repo.put_flags(_TENANT, _flags_row(checked_by="sweep", now="2026-08-14T01:00:00Z"))

        row = repo.get_flags(_TENANT, "person")
        assert row["flags"] == []
        assert row["needs_attention"] is False
        assert row["checked_by"] == "sweep"


class TestAnOlderCheckCannotOverwriteANewerOne:
    """Two writers race, and ``checked_version`` cannot adjudicate between them.

    The event-driven worker and the sweep both write this row, and so do two concurrent
    events about the same partition. The case with teeth is ``PipelineDeleted`` and
    ``PipelineCreated`` for the same workflow id, delivered in either order: both checks
    read the SAME view at the SAME lifecycle version, so ``checked_version`` is identical
    and cannot say which conclusion is current. ``checked_at`` is the only thing that
    differs, so the put is conditional on it.
    """

    def test_the_first_write_lands_with_no_row_present(self, repo):
        repo.put_flags(_TENANT, _flags_row(now="2026-08-14T00:00:00Z"))
        assert repo.get_flags(_TENANT, "person")["checked_at"] == "2026-08-14T00:00:00Z"

    def test_a_NEWER_check_replaces_an_older_conclusion(self, repo):
        from domain.view_drift import SEVERITY_ATTENTION, ViewFlag

        repo.put_flags(
            _TENANT,
            _flags_row(
                flags=[ViewFlag(kind="workflow-missing", severity=SEVERITY_ATTENTION, message="m")],
                now="2026-08-14T00:00:00Z",
            ),
        )
        repo.put_flags(_TENANT, _flags_row(now="2026-08-14T00:05:00Z"))

        row = repo.get_flags(_TENANT, "person")
        assert row["flags"] == []
        assert row["checked_at"] == "2026-08-14T00:05:00Z"

    def test_an_OLDER_check_arriving_LAST_is_discarded(self, repo):
        """The interleaving that motivates the whole condition.

        ``PipelineCreated`` is processed and writes a clean row; the older
        ``PipelineDeleted`` check finishes afterwards and would otherwise reinstate a
        workflow-missing flag for a workflow that now exists.
        """
        from domain.view_drift import SEVERITY_ATTENTION, ViewFlag

        repo.put_flags(_TENANT, _flags_row(now="2026-08-14T00:05:00Z", checked_by="event:new"))
        repo.put_flags(
            _TENANT,
            _flags_row(
                flags=[ViewFlag(kind="workflow-missing", severity=SEVERITY_ATTENTION, message="m")],
                now="2026-08-14T00:00:00Z",
                checked_by="event:old",
            ),
        )

        row = repo.get_flags(_TENANT, "person")
        assert row["flags"] == []
        assert row["checked_by"] == "event:new"

    def test_losing_the_race_is_a_no_op_not_an_error(self, repo):
        """The row already holds a more recent conclusion, which is what the losing write
        was trying to produce. Raising would DLQ a record whose work is already done."""
        repo.put_flags(_TENANT, _flags_row(now="2026-08-14T00:05:00Z"))
        repo.put_flags(_TENANT, _flags_row(now="2026-08-14T00:00:00Z"))  # must not raise

    def test_an_identical_timestamp_does_not_land_twice(self, repo):
        """Strictly-newer, not newer-or-equal: a redelivered event carries the same
        ``checked_at`` and re-running its conclusion cannot improve on itself."""
        repo.put_flags(_TENANT, _flags_row(now="2026-08-14T00:00:00Z", checked_by="first"))
        repo.put_flags(_TENANT, _flags_row(now="2026-08-14T00:00:00Z", checked_by="second"))
        assert repo.get_flags(_TENANT, "person")["checked_by"] == "first"

    def test_a_row_with_no_timestamp_still_writes(self, repo):
        """Every caller passes one; this keeps a caller that forgot from silently never
        writing, which would be a drift plane that appears to work and stores nothing."""
        row = _flags_row()
        row.pop("checked_at")
        repo.put_flags(_TENANT, row)
        assert repo.get_flags(_TENANT, "person") is not None

    def test_a_real_client_error_is_NOT_swallowed(self, repo, monkeypatch):
        """Only the conditional failure is tolerated. A throttle or an access denial has to
        reach the caller, which is what routes the record to the DLQ."""
        import infra.views_repository as module
        from botocore.exceptions import ClientError

        class _Denied:
            def put_item(self, **_kwargs):
                raise ClientError(
                    {"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "PutItem"
                )

        monkeypatch.setattr(module, "_table", lambda: _Denied())
        with pytest.raises(ClientError):
            repo.put_flags(_TENANT, _flags_row())


class TestTheOverviewRead:
    """The management surface's one read per partition.

    Two properties carry the design: it includes VERSION rows (the only trace an archived
    view leaves) and it EXCLUDES definition bodies (which are the whole cost of the read).
    """

    def test_it_returns_the_four_row_kinds_the_surface_folds(self, repo):
        from domain.view_definitions import build_draft_row, build_version_row

        _publish(repo, "person")
        repo.put_draft(
            _TENANT,
            "person",
            build_draft_row(
                entity_type_id="person",
                scope="tenant",
                definition=_definition(),
                revision=1,
                actor="u",
                now="t",
            ),
            expected_revision=None,
        )
        repo.put_flags(_TENANT, _flags_row())
        boto3.resource("dynamodb", region_name="us-east-1").Table(_TABLE).put_item(
            Item={
                "PK": f"TENANT#{_TENANT}",
                **build_version_row(
                    entity_type_id="person",
                    scope="tenant",
                    definition=_definition(),
                    version=1,
                    actor="u",
                    now="t",
                    draft_row={"created_by": "u", "created_at": "t"},
                ),
            }
        )

        kinds = sorted(row["row_kind"] for row in repo.list_overview_rows(_TENANT))
        assert kinds == ["ACTIVE", "DRAFT", "FLAGS", "VERSION"]

    def test_it_EXCLUDES_the_definition_bodies(self, repo):
        """The load-bearing efficiency property, asserted rather than assumed.

        A partition's definition bodies are an order of magnitude larger than everything
        else in it combined, and the overview renders none of them — it needs status,
        lineage and flags. Without the projection this read would pull every stored view
        body in the tenant to draw a table of chips.
        """
        _publish(repo, "person")
        rows = repo.list_overview_rows(_TENANT)
        assert rows
        for row in rows:
            assert "definition" not in row

    def test_it_still_carries_every_LINEAGE_field_the_fold_reads(self, repo):
        """A ProjectionExpression is an allowlist, so a field nobody named is a field the
        surface silently renders as empty.

        Asserted on a VERSION row because that is where lineage lives — the ACTIVE row
        carries none by contract (`build_active_row` takes no lineage arguments at all).
        """
        from domain.view_definitions import build_version_row

        boto3.resource("dynamodb", region_name="us-east-1").Table(_TABLE).put_item(
            Item={
                "PK": f"TENANT#{_TENANT}",
                **build_version_row(
                    entity_type_id="person",
                    scope="tenant",
                    definition=_definition(),
                    version=4,
                    actor="u",
                    now="2026-08-14T00:00:00Z",
                    draft_row={
                        "generation_provenance": "template",
                        "source_template": "person-template",
                        "source_version": "2",
                        "created_by": "u",
                        "created_at": "t",
                    },
                ),
            }
        )
        row = next(r for r in repo.list_overview_rows(_TENANT) if r["row_kind"] == "VERSION")
        assert row["entity_type_id"] == "person"
        assert row["version"] == 4
        assert row["scope"] == "tenant"
        assert row["generation_provenance"] == "template"
        assert row["source_template"] == "person-template"
        assert row["source_version"] == "2"

    def test_a_WIZARD_row_is_returned_without_its_answers(self, repo):
        """The wizard change lets the WIZARD row through — the ``◔ Wizard in progress`` chip is
        a fact about its existence, so excluding it made the chip unrenderable.

        What must NOT come through is ``answers``: ``_OVERVIEW_ATTRIBUTES`` is a
        projection allowlist, and the list read stays a read of scalars. The answers
        need the point read the resume path already does.
        """
        boto3.resource("dynamodb", region_name="us-east-1").Table(_TABLE).put_item(
            Item={
                "PK": f"TENANT#{_TENANT}",
                "SK": "VIEW#person#WIZARD",
                "row_kind": "WIZARD",
                "entity_type_id": "person",
                "revision": 3,
                "updated_by": "sam@example.com",
                "answers": {"startingPoint": "template", "kind": "event"},
            }
        )
        rows = repo.list_overview_rows(_TENANT)
        assert [r["row_kind"] for r in rows] == ["WIZARD"]
        assert rows[0]["updated_by"] == "sam@example.com"
        assert rows[0]["revision"] == 3
        assert "answers" not in rows[0]

    def test_numbers_come_back_as_numbers(self, repo):
        from decimal import Decimal

        _publish(repo, "person", version=7)
        row = next(r for r in repo.list_overview_rows(_TENANT) if r["row_kind"] == "ACTIVE")
        assert row["version"] == 7
        assert not isinstance(row["version"], Decimal)

    def test_it_is_partitioned(self, repo):
        _publish(repo, "person")
        assert repo.list_overview_rows("tenant-b") == []

    def test_an_empty_partition_is_an_empty_list(self, repo):
        assert repo.list_overview_rows("tenant-nobody") == []


class TestPartitionDiscovery:
    """The sweep's one non-tenant-scoped read.

    "Which tenants have published a view" is a question ABOUT partitions, so no Query can
    express it. It replaced a declared partition list that made the reconciliation backstop
    cover zero tenant views.
    """

    def test_it_finds_a_partition_holding_a_published_view(self, repo):
        _publish(repo, "person")
        assert repo.list_active_view_partitions() == {_TENANT}

    def test_it_finds_EVERY_such_partition_and_strips_the_key_prefix(self, repo):
        from domain.view_definitions import build_active_row

        for tenant in ("tenant-a", "tenant-b", "SYSTEM"):
            repo.put_active(
                tenant,
                "person",
                build_active_row(
                    entity_type_id="person",
                    scope="tenant",
                    definition=_definition(),
                    version=1,
                    published_by="u",
                    published_at="t",
                ),
            )
        assert repo.list_active_view_partitions() == {"tenant-a", "tenant-b", "SYSTEM"}

    def test_an_empty_table_discovers_nothing(self, repo):
        assert repo.list_active_view_partitions() == set()

    def test_a_partition_with_only_a_DRAFT_is_not_discovered(self, repo):
        """Discovery keys on the same row kind the sweep re-checks, so it cannot report a
        partition with nothing to do."""
        from domain.view_definitions import build_draft_row

        repo.put_draft(
            _TENANT,
            "person",
            build_draft_row(
                entity_type_id="person",
                scope="tenant",
                definition=_definition(),
                revision=1,
                actor="u",
                now="t",
            ),
            expected_revision=None,
        )
        assert repo.list_active_view_partitions() == set()

    def test_a_FLAGS_row_alone_does_not_make_a_partition_discoverable(self, repo):
        """Otherwise the sweep would keep sweeping a tenant whose views were all archived,
        forever, on the strength of its own leftover output."""
        repo.put_flags(_TENANT, _flags_row())
        assert repo.list_active_view_partitions() == set()

    def test_one_partition_with_many_views_is_reported_once(self, repo):
        _publish(repo, "person")
        _publish(repo, "location")
        assert repo.list_active_view_partitions() == {_TENANT}

    def test_it_is_partitioned(self, repo):
        repo.put_flags(_TENANT, _flags_row())
        assert repo.get_flags("tenant-b", "person") is None

    def test_it_lands_on_the_key_story_1_1_reserved(self, repo):
        """Read back through the raw key, so the SK convention is pinned end to end."""
        repo.put_flags(_TENANT, _flags_row())
        import boto3 as _boto3

        item = (
            _boto3.resource("dynamodb", region_name="us-east-1")
            .Table(_TABLE)
            .get_item(Key={"PK": f"TENANT#{_TENANT}", "SK": "VIEW#person#FLAGS"})
            .get("Item")
        )
        assert item is not None
        assert item["row_kind"] == "FLAGS"


class TestAFlagsRowIsNotAView:
    def test_the_management_list_does_not_show_it(self, repo):
        """The list's ``row_kind`` filter already excluded FLAGS before anything wrote one.

        Asserted because a FLAGS row leaking into the list would appear as a view with no
        definition and no status — and the filter is server-side, so nothing downstream
        would catch it.
        """
        _publish(repo)
        repo.put_flags(_TENANT, _flags_row())

        items, _cursor = repo.list_views_for_tenant(_TENANT)
        assert {item["row_kind"] for item in items} == {"ACTIVE"}

    def test_and_it_does_not_show_up_as_a_published_view_either(self, repo):
        _publish(repo)
        repo.put_flags(_TENANT, _flags_row())
        rows = repo.list_active_views(_TENANT)
        assert [row["row_kind"] for row in rows] == ["ACTIVE"]


class TestListActiveViewsIsTheFanOutSet:
    def test_it_returns_every_published_view_in_the_partition(self, repo):
        _publish(repo, "person")
        _publish(repo, "location")
        rows = repo.list_active_views(_TENANT)
        assert sorted(row["entity_type_id"] for row in rows) == ["location", "person"]

    def test_it_carries_the_body_so_no_second_read_is_needed(self, repo):
        """The ACTIVE row embeds its published snapshot, which is what lets the
        drift plane re-validate from the fan-out read alone."""
        _publish(repo, "person")
        assert repo.list_active_views(_TENANT)[0]["definition"] == _definition("person")

    def test_it_excludes_DRAFTS(self, repo):
        """Drafts are re-validated on every save by the semantic gate, and one
        mid-composition legitimately fails the publish-only rules."""
        from domain.view_definitions import build_draft_row

        repo.put_draft(
            _TENANT,
            "person",
            build_draft_row(
                entity_type_id="person",
                scope="tenant",
                definition=_definition(),
                revision=1,
                actor="u",
                now="t",
            ),
            expected_revision=None,
        )
        assert repo.list_active_views(_TENANT) == []

    def test_it_excludes_VERSION_history(self, repo):
        """Only the CURRENT published body is what readers see; a superseded version is
        history, and flagging it would report defects nobody can encounter."""
        from domain.view_definitions import build_version_row

        version_row = build_version_row(
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
            version=1,
            actor="u",
            now="t",
            draft_row={"created_by": "u", "created_at": "t"},
        )
        # Written through the raw table: the repository's own writers all mint the row kind
        # they own, so a VERSION row in the partition has to be placed directly.
        boto3.resource("dynamodb", region_name="us-east-1").Table(_TABLE).put_item(
            Item={"PK": f"TENANT#{_TENANT}", **version_row}
        )

        assert repo.list_active_views(_TENANT) == []

    def test_an_empty_partition_is_an_empty_list_not_an_error(self, repo):
        assert repo.list_active_views("tenant-nobody") == []

    def test_it_is_partitioned(self, repo):
        _publish(repo, "person")
        assert repo.list_active_views("tenant-b") == []


class TestTheRecipeSurvivesTheOverviewProjection:
    """The behavioural half of the projection guard — a row written, read back through the
    REAL ``ProjectionExpression``, and folded.

    ``test_views_overview_projection.py`` pins the allowlist structurally. This pins the
    consequence: the ``_rebuild_refusal`` answering ``None`` for a wizard-generated
    view requires ``generation_answers`` to make it through the projection, and the projection
    is the one place a hand-built fold fixture cannot see.

    Shipped without this, and a deployment showed it immediately: every wizard- and
    AI-generated view reported ``answers-unavailable``, so the management surface told authors
    that a view the wizard had made minutes earlier "was made before the platform started
    recording how" — while the rebuild route, which point-reads the whole row, accepted a
    rebuild for the same view.
    """

    def test_a_wizard_drafts_answers_reach_the_overview_row(self, repo):
        from domain.view_definitions import build_draft_row

        repo.put_draft(
            _TENANT,
            "person",
            build_draft_row(
                entity_type_id="person",
                scope="tenant",
                definition=_definition(),
                revision=1,
                actor="u",
                now="t",
                generation_provenance="wizard",
                generation_answers={"kind": "media"},
            ),
            expected_revision=None,
        )

        row = next(r for r in repo.list_overview_rows(_TENANT) if r["row_kind"] == "DRAFT")

        assert row.get("generation_provenance") == "wizard"
        assert row.get("generation_answers") == {"kind": "media"}

    def test_the_folded_row_OFFERS_a_rebuild(self, repo):
        """The property an author sees. Asserted through the projection, not over a dict."""
        from domain.view_definitions import build_draft_row
        from domain.view_overview import _rebuild_refusal

        repo.put_draft(
            _TENANT,
            "person",
            build_draft_row(
                entity_type_id="person",
                scope="tenant",
                definition=_definition(),
                revision=1,
                actor="u",
                now="t",
                generation_provenance="wizard",
                generation_answers={"kind": "media"},
            ),
            expected_revision=None,
        )
        row = next(r for r in repo.list_overview_rows(_TENANT) if r["row_kind"] == "DRAFT")

        assert _rebuild_refusal(row) is None

    def test_a_wizard_row_with_NO_answers_still_reports_answers_unavailable(self, repo):
        """The counterweight, so the fix cannot be "always return None".

        A provenance that claims a recipe with no answers behind it is a real state — a row
        written before that change — and it keeps its own reason, because the remedy is a fresh
        wizard run rather than "this cannot be rebuilt".
        """
        from domain.view_definitions import build_draft_row
        from domain.view_overview import _rebuild_refusal

        repo.put_draft(
            _TENANT,
            "person",
            build_draft_row(
                entity_type_id="person",
                scope="tenant",
                definition=_definition(),
                revision=1,
                actor="u",
                now="t",
                generation_provenance="wizard",
            ),
            expected_revision=None,
        )
        row = next(r for r in repo.list_overview_rows(_TENANT) if r["row_kind"] == "DRAFT")

        assert _rebuild_refusal(row) == "answers-unavailable"
