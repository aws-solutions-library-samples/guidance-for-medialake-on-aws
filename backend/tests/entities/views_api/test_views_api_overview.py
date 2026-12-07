"""`GET /entity-views/overview` — the management surface's read model.

Drives the REAL Lambda entry over moto, because the claims this route makes are about
JOINS across two partitions and two tables, and a mocked repository would let every one of
them pass while the reads went nowhere.

What is worth asserting here rather than in `test_view_overview.py` (which owns the fold):

* the route reads BOTH partitions and both tables, so a platform seed and a tenant type
  both produce rows;
* it is not paginated and says how many rows it returned;
* the literal path does not collide with `GET /entity-views/{entityTypeId}`;
* nulls SURVIVE serialization — `checkedAt: null` is the "never checked" fact and an
  `exclude_none` would silently delete it;
* tenant isolation, and the permission gate.
"""

from __future__ import annotations

import json

import boto3
import pytest
from infra.repositories import SYSTEM_TENANT_ID
from moto import mock_aws

VIEWS_TABLE = "test-entity-views-table"
ENTITIES_TABLE = "test-entities-table"
_TENANT_A = "tenant-a"
_ALL_PERMS = "entity-views:create,entity-views:update,entity-views:delete"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entity-views")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entity-views")
    monkeypatch.setenv("ENTITY_VIEWS_TABLE_NAME", VIEWS_TABLE)
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", ENTITIES_TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", ENTITIES_TABLE)


def _create_pk_sk_table(ddb, name: str) -> None:
    ddb.create_table(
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


@pytest.fixture
def tables():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_pk_sk_table(ddb, VIEWS_TABLE)
        _create_pk_sk_table(ddb, ENTITIES_TABLE)
        import infra.repositories as entities_repo
        import infra.views_repository as views_repo

        entities_repo._dynamodb_resource = None
        views_repo._dynamodb_resource = None
        views_repo._ll_client = None
        repo = entities_repo.EntityRepository()
        repo.upsert_entity_type(
            SYSTEM_TENANT_ID, "sch-person", slug="person", display_name="Person", origin="system"
        )
        repo.upsert_entity_type(
            _TENANT_A, "sch-character", slug="character", display_name="Character"
        )
        yield ddb
        entities_repo._dynamodb_resource = None
        views_repo._dynamodb_resource = None
        views_repo._ll_client = None


def _event(*, tenant_id: str = _TENANT_A, permissions: str = _ALL_PERMS) -> dict:
    claims = {"custom:tenant_id": tenant_id, "sub": "user-1"}
    if permissions:
        claims["custom:permissions"] = permissions
    return {
        "httpMethod": "GET",
        "path": "/entity-views/overview",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": claims},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _definition(entity_type_id: str) -> dict:
    return {
        "schemaVersion": "1",
        "entityTypeId": entity_type_id,
        "scope": "tenant",
        "header": {"titleBinding": "name"},
        "sections": [{"id": "s", "component": "metadata-table", "placement": {"rail": True}}],
    }


def _views_repo():
    from infra.views_repository import ViewsRepository

    return ViewsRepository()


def _publish(partition: str, entity_type_id: str, *, version: int = 1, scope: str = "tenant"):
    """Write the ACTIVE row directly — the overview only ever READS published bodies."""
    from domain.view_definitions import build_active_row

    _views_repo().put_active(
        partition,
        entity_type_id,
        build_active_row(
            entity_type_id=entity_type_id,
            scope=scope,
            definition=_definition(entity_type_id),
            version=version,
            published_by="user-1",
            published_at="2026-08-14T00:00:00Z",
        ),
    )


def _overview(views_handler, lambda_context, **kwargs) -> dict:
    response = views_handler(_event(**kwargs), lambda_context)
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])["data"]


def _rows(data) -> dict:
    return {item["entityTypeId"]: item for item in data["items"]}


class TestItAnswersTheWholeSurfaceInOneRequest:
    def test_every_entity_type_gets_a_row_even_with_no_views_at_all(
        self, tables, views_handler, lambda_context
    ):
        """The floor. Two types exist, neither has a view, and both must be listed with
        the truth: readers get the generic screen."""
        data = _overview(views_handler, lambda_context)
        rows = _rows(data)
        assert set(rows) == {"person", "character"}
        assert data["count"] == 2
        for row in rows.values():
            assert row["status"] == "none"
            assert row["consumersSee"] == "generic-fallback"

    def test_it_reads_BOTH_partitions(self, tables, views_handler, lambda_context):
        """A tenant's own view and a platform seed are different rungs of one ladder, and a
        route that read only the caller's partition would report the platform default as
        "no view" for every type the platform ships."""
        _publish(SYSTEM_TENANT_ID, "person", version=3, scope="platform")
        _publish(_TENANT_A, "character", version=2)

        rows = _rows(_overview(views_handler, lambda_context))
        assert rows["person"]["status"] == "platform-default"
        assert rows["person"]["platformVersion"] == 3
        assert rows["person"]["consumersSee"] == "platform-default"
        assert rows["character"]["status"] == "published"
        assert rows["character"]["version"] == 2
        assert rows["character"]["consumersSee"] == "this-view"

    def test_a_tenant_view_of_a_platform_type_reports_BOTH_versions(
        self, tables, views_handler, lambda_context
    ):
        """The admin needs to know what they overrode, not just that they overrode."""
        _publish(SYSTEM_TENANT_ID, "person", version=3, scope="platform")
        _publish(_TENANT_A, "person", version=1)

        row = _rows(_overview(views_handler, lambda_context))["person"]
        assert row["status"] == "published"
        assert row["version"] == 1
        assert row["platformVersion"] == 3
        assert row["consumersSee"] == "this-view"

    def test_it_returns_a_count_and_no_cursor(self, tables, views_handler, lambda_context):
        """Not paginated, deliberately: the caller filters and counts the whole set, and a
        page boundary would make "2 need attention" a claim about the page."""
        data = _overview(views_handler, lambda_context)
        assert data["count"] == len(data["items"])
        assert "pagination" not in data
        assert "nextCursor" not in data

    def test_the_literal_path_does_not_resolve_as_an_entity_type_id(
        self, tables, views_handler, lambda_context
    ):
        """`overview` is not a slug. Powertools buckets static routes ahead of dynamic
        ones, so this must not fall through to `GET /entity-views/{entityTypeId}` — which
        would 404 with ENTITYVIEW-006 for a type named "overview"."""
        data = _overview(views_handler, lambda_context)
        assert "items" in data


class TestTheDriftFlagsArriveFolded:
    def _flags_row(self, entity_type_id: str, **overrides):
        from domain.view_drift import SEVERITY_ATTENTION, ViewFlag, build_flags_row

        base = {
            "entity_type_id": entity_type_id,
            "scope": "tenant",
            "flags": [
                ViewFlag(
                    kind="stale-bindings",
                    severity=SEVERITY_ATTENTION,
                    message="2 binding(s) no longer resolve",
                    count=2,
                )
            ],
            "findings": [],
            "field_set_resolved": True,
            "checked_version": 1,
            "trigger": "SchemaVersionPublished",
            "checked_by": "event:e1",
            "now": "2026-08-14T00:00:00Z",
        }
        base.update(overrides)
        _views_repo().put_flags(_TENANT_A, build_flags_row(**base))

    def test_a_flagged_view_carries_its_chips_and_the_attention_boolean(
        self, tables, views_handler, lambda_context
    ):
        """One request, no per-row fan-out — the projection the drift plane declined to build on
        the paginated list and left for the overview."""
        _publish(_TENANT_A, "character")
        self._flags_row("character")

        row = _rows(_overview(views_handler, lambda_context))["character"]
        assert [f["kind"] for f in row["flags"]] == ["stale-bindings"]
        assert row["flags"][0]["count"] == 2
        assert row["needsAttention"] is True
        assert row["checkedAt"] == "2026-08-14T00:00:00Z"

    def test_NEVER_CHECKED_survives_serialization_as_an_explicit_null(
        self, tables, views_handler, lambda_context
    ):
        """The assertion that stops an `exclude_none` from being added later.

        "Never checked" and "checked, clean" are different facts, and the only thing
        carrying the difference on the wire is a null `checkedAt` beside an empty `flags`.
        Dropping null keys would collapse them and let an unchecked view render as healthy.
        """
        _publish(_TENANT_A, "character")
        row = _rows(_overview(views_handler, lambda_context))["character"]
        assert "checkedAt" in row
        assert row["checkedAt"] is None
        assert row["flags"] == []

    def test_a_clean_check_is_distinguishable_from_never_checked(
        self, tables, views_handler, lambda_context
    ):
        _publish(_TENANT_A, "character")
        self._flags_row("character", flags=[])

        row = _rows(_overview(views_handler, lambda_context))["character"]
        assert row["flags"] == []
        assert row["checkedAt"] == "2026-08-14T00:00:00Z"
        assert row["needsAttention"] is False

    def test_a_null_version_also_survives(self, tables, views_handler, lambda_context):
        """Same reason: the surface renders "—" for no version and must not have to guess
        whether an absent key means zero."""
        row = _rows(_overview(views_handler, lambda_context))["character"]
        assert "version" in row
        assert row["version"] is None


class TestArchivedIsVisible:
    def test_an_archived_view_reports_archived_AND_the_platform_resolution(
        self, tables, views_handler, lambda_context
    ):
        """Archiving end to end through the real route: archiving deletes the ACTIVE pointer, so
        only the VERSION rows the read includes can tell this apart from "never had one".
        """
        from domain.view_definitions import build_version_row

        _publish(SYSTEM_TENANT_ID, "person", version=1, scope="platform")
        boto3.resource("dynamodb", region_name="us-east-1").Table(VIEWS_TABLE).put_item(
            Item={
                "PK": f"TENANT#{_TENANT_A}",
                **build_version_row(
                    entity_type_id="person",
                    scope="tenant",
                    definition=_definition("person"),
                    version=1,
                    actor="user-1",
                    now="2026-08-14T00:00:00Z",
                    draft_row={"created_by": "user-1", "created_at": "t"},
                ),
            }
        )

        row = _rows(_overview(views_handler, lambda_context))["person"]
        assert row["status"] == "archived"
        assert row["consumersSee"] == "platform-default"
        assert row["versionCount"] == 1


class TestVersionHistory:
    """`GET /entity-views/{id}/versions` — the side panel's history and rollback targets."""

    def _publish_version(self, entity_type_id: str, version: int, **draft_extras):
        from domain.view_definitions import build_version_row

        boto3.resource("dynamodb", region_name="us-east-1").Table(VIEWS_TABLE).put_item(
            Item={
                "PK": f"TENANT#{_TENANT_A}",
                **build_version_row(
                    entity_type_id=entity_type_id,
                    scope="tenant",
                    definition=_definition(entity_type_id),
                    version=version,
                    actor="a.reyes",
                    now=f"2026-08-{version:02d}T00:00:00Z",
                    draft_row={"created_by": "a.reyes", "created_at": "t", **draft_extras},
                ),
            }
        )

    def _versions(self, views_handler, lambda_context, entity_type_id="character"):
        event = _event()
        event["path"] = f"/entity-views/{entity_type_id}/versions"
        event["pathParameters"] = {"entity_type_id": entity_type_id}
        response = views_handler(event, lambda_context)
        assert response["statusCode"] == 200, response["body"]
        return json.loads(response["body"])["data"]

    def test_it_returns_versions_newest_first_without_bodies(
        self, tables, views_handler, lambda_context
    ):
        """The bodies are stored verbatim and forever, so returning them would make a list
        of dates grow with a type's whole authoring history."""
        for version in (1, 2, 3):
            self._publish_version("character", version)

        data = self._versions(views_handler, lambda_context)
        assert [item["version"] for item in data["items"]] == [3, 2, 1]
        assert data["count"] == 3
        for item in data["items"]:
            assert "definition" not in item

    def test_the_current_version_is_the_ACTIVE_pointer_not_the_maximum(
        self, tables, views_handler, lambda_context
    ):
        """The assertion that survives a rollback.

        Rollback re-promotes a prior version WITHOUT minting a new one, so the live pointer
        can be any number in the list. A panel that assumed "current = highest" would offer
        "roll back" to the very version readers are already being served.
        """
        for version in (1, 2, 3):
            self._publish_version("character", version)
        _publish(_TENANT_A, "character", version=2)  # rolled back to v2

        items = {
            item["version"]: item for item in self._versions(views_handler, lambda_context)["items"]
        }
        assert items[2]["isCurrent"] is True
        assert items[3]["isCurrent"] is False

    def test_a_type_with_no_history_returns_an_empty_list_not_a_404(
        self, tables, views_handler, lambda_context
    ):
        """The panel renders "no history yet" for a draft; a 404 would make an ordinary
        state look like a failure."""
        data = self._versions(views_handler, lambda_context)
        assert data["items"] == []
        assert data["count"] == 0

    def test_lineage_and_authorship_ride_each_version(self, tables, views_handler, lambda_context):
        """The panel names who published what and where it came from — and `editors` is the
        draft's trail, carried onto the version row so it survives the draft's deletion."""
        self._publish_version(
            "character", 1, generation_provenance="template", source_template="tpl", updated_by="b"
        )
        item = self._versions(views_handler, lambda_context)["items"][0]
        assert item["createdBy"] == "a.reyes"
        assert item["createdAt"] == "2026-08-01T00:00:00Z"
        assert item["generationProvenance"] == "template"
        assert item["sourceTemplate"] == "tpl"
        assert item["editors"] == ["a.reyes", "b"]


class TestAccessIsServerGated:
    def test_a_caller_with_no_management_permission_is_refused(
        self, tables, views_handler, lambda_context
    ):
        """The surface is gated on the server, not by hiding a nav item."""
        response = views_handler(_event(permissions="entities:read"), lambda_context)
        assert response["statusCode"] == 403

    def test_another_tenants_views_are_invisible(self, tables, views_handler, lambda_context):
        """Partitioned like everything else. A neighbour's published view must not appear,
        and must not move this tenant's `consumersSee`."""
        _publish("tenant-b", "character", version=9)

        row = _rows(_overview(views_handler, lambda_context))["character"]
        assert row["status"] == "none"
        assert row["version"] is None
        assert row["consumersSee"] == "generic-fallback"


class TestVersionCurrencyIsALiveRead:
    """The fifth read, and the one that must fail soft.

    Currency comes from the Templates bulk currency surface on every request (
    Templates owns lineage, targeting and availability, so nothing caches its answer
    here). What matters at the route level is the wiring and the degradation: a
    Templates outage costs this surface one column, never the render, and never renders
    as ``current``.
    """

    @staticmethod
    def _stub(monkeypatch, views_modules, answers):
        class _Fake:
            def __init__(self):
                self.calls = []

            def currency(self, runtime_ids, *, tenant_id):
                self.calls.append((sorted(runtime_ids), tenant_id))
                return answers

        fake = _Fake()
        monkeypatch.setattr(views_modules["list_overview"], "_templates", fake)
        return fake

    def test_the_answer_populates_source_currency_and_lineage(
        self, tables, views_handler, lambda_context, monkeypatch, views_modules
    ):
        from domain.view_update_availability import SourceUpdateAvailability

        self._stub(
            monkeypatch,
            views_modules,
            {
                "person": SourceUpdateAvailability(
                    currency="update-available",
                    plane="resource",
                    entry_id="person-entity-view",
                    imported_version="1.0.0",
                    newest_version="1.1.0",
                )
            },
        )
        _publish(SYSTEM_TENANT_ID, "person", version=1, scope="platform")
        rows = _rows(_overview(views_handler, lambda_context))
        assert rows["person"]["sourceCurrency"] == "update-available"
        # Templates OWNS lineage, so its answer is what the Source column shows — the
        # row's own passthrough has no writer anywhere and can only be stale.
        assert rows["person"]["sourceTemplate"] == "person-entity-view"
        assert rows["person"]["sourceVersion"] == "1.0.0"

    def test_a_confirmed_import_corrects_a_blank_provenance(
        self, tables, views_handler, lambda_context, monkeypatch, views_modules
    ):
        """Every row reads ``blank`` because nothing writes provenance — which renders
        "tenant-authored" for a platform seed that demonstrably came from a template."""
        from domain.view_update_availability import SourceUpdateAvailability

        self._stub(
            monkeypatch,
            views_modules,
            {
                "person": SourceUpdateAvailability(
                    currency="current", plane="resource", entry_id="pev"
                )
            },
        )
        _publish(SYSTEM_TENANT_ID, "person", version=1, scope="platform")
        rows = _rows(_overview(views_handler, lambda_context))
        assert rows["person"]["generationProvenance"] == "template"

    def test_a_type_with_no_answer_is_unknown_never_current(
        self, tables, views_handler, lambda_context, monkeypatch, views_modules
    ):
        self._stub(monkeypatch, views_modules, {})
        _publish(_TENANT_A, "character", version=1)
        rows = _rows(_overview(views_handler, lambda_context))
        assert rows["character"]["sourceCurrency"] == "unknown"
        assert rows["character"]["generationProvenance"] == "blank"

    def test_every_rendered_type_is_asked_about_in_one_call(
        self, tables, views_handler, lambda_context, monkeypatch, views_modules
    ):
        """One bulk call for the page, not one per row — the whole reason the Templates
        surface is a bulk route."""
        fake = self._stub(monkeypatch, views_modules, {})
        _publish(SYSTEM_TENANT_ID, "person", version=1, scope="platform")
        _overview(views_handler, lambda_context)
        assert fake.calls == [(["character", "person"], _TENANT_A)]

    def test_the_system_partition_is_never_asked(
        self, tables, views_handler, lambda_context, monkeypatch, views_modules
    ):
        """Lineage is stored per tenant so SYSTEM has none by construction, and the
        authorizer refuses a service call naming SYSTEM as its tenant (that
        fence). Asking would spend a call to be told nothing."""
        fake = self._stub(monkeypatch, views_modules, {})
        data = _overview(views_handler, lambda_context, tenant_id=SYSTEM_TENANT_ID)
        assert fake.calls == []
        assert all(row["sourceCurrency"] == "unknown" for row in data["items"])

    def test_a_gateway_failure_does_not_break_the_render(
        self, tables, views_handler, lambda_context, monkeypatch, views_modules
    ):
        """The gateway is written not to raise; if it ever does, this surface is still
        the tenant's only map of their views and must come back."""

        class _Exploding:
            def currency(self, runtime_ids, *, tenant_id):
                raise RuntimeError("templates is down")

        monkeypatch.setattr(views_modules["list_overview"], "_templates", _Exploding())
        _publish(_TENANT_A, "character", version=1)
        response = views_handler(_event(), lambda_context)
        assert response["statusCode"] == 200, response["body"]
        rows = _rows(json.loads(response["body"])["data"])
        assert rows["character"]["sourceCurrency"] == "unknown"
