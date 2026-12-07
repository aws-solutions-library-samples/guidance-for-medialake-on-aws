"""`GET /entity-views/{id}/template-diff` — drift against the source release.

Drives the REAL Lambda entry over moto with the Templates gateway stubbed: the claims
this route makes are about COMPOSITION — which of the tenant's two documents is compared,
when a diff is attempted at all, and what the response says when it is not — and the
gateway's own behaviour is asserted in ``infra/test_templates_gateway.py``.

The properties worth holding here:

* the comparand is ACTIVE when there is one, DRAFT only when there is not, and the
  response NAMES which — the client cannot derive it from ``hasDraft``;
* ``diff`` is ABSENT rather than empty when the release body could not be read, because
  an empty diff means "these agree" and would invite adopting nothing over real work;
* a diff is still computed when the only obstacle is the tenant's own draft — that is
  precisely the information that tells them whether resolving it is worth it;
* the response never camel-mangles the diff, whose values address authored keys.

"""

from __future__ import annotations

import json

import boto3
import pytest
from domain.view_update_availability import SourceUpdateAvailability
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
        entities_repo.EntityRepository().upsert_entity_type(
            SYSTEM_TENANT_ID, "sch-person", slug="person", display_name="Person", origin="system"
        )
        yield ddb
        entities_repo._dynamodb_resource = None
        views_repo._dynamodb_resource = None
        views_repo._ll_client = None


class _FakeTemplates:
    """Stands in for the gateway. Records what it was asked."""

    def __init__(self, *, currency=None, body=None) -> None:
        self._currency = currency
        self._body = body
        self.currency_calls: list[tuple] = []
        self.body_calls: list[dict] = []

    def currency(self, runtime_ids, *, tenant_id):
        self.currency_calls.append((list(runtime_ids), tenant_id))
        if self._currency is None:
            return {}
        return dict.fromkeys(runtime_ids, self._currency)

    def release_body(self, *, plane, entry_id, version, tenant_id):
        self.body_calls.append(
            {"plane": plane, "entry_id": entry_id, "version": version, "tenant_id": tenant_id}
        )
        return self._body


@pytest.fixture
def stub_templates(monkeypatch, views_modules):
    """Swap the route module's gateway singleton.

    Reached through ``views_modules`` rather than ``import routes.template_diff``: the
    conftest loads the views_api Lambda in a swap window and deletes ``routes.*`` from
    ``sys.modules`` on the way out, so a bare import here would find nothing (or, worse,
    the entities *api* Lambda's ``routes`` package).
    """

    def _install(*, currency=None, body=None):
        fake = _FakeTemplates(currency=currency, body=body)
        monkeypatch.setattr(views_modules["template_diff"], "_templates", fake)
        return fake

    return _install


def _update_available(**overrides):
    facts = {
        "currency": "update-available",
        "plane": "resource",
        "entry_id": "person-entity-view",
        "imported_version": "1.0.0",
        "newest_version": "1.1.0",
    }
    facts.update(overrides)
    return SourceUpdateAvailability(**facts)


def _event(entity_type_id="person", *, tenant_id=_TENANT_A, permissions=_ALL_PERMS) -> dict:
    claims = {"custom:tenant_id": tenant_id, "sub": "user-1"}
    if permissions:
        claims["custom:permissions"] = permissions
    return {
        "httpMethod": "GET",
        "path": f"/entity-views/{entity_type_id}/template-diff",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"entity_type_id": entity_type_id},
        "queryStringParameters": {},
        "requestContext": {"authorizer": {"claims": claims}, "requestId": "test-req-id"},
        "body": None,
        "isBase64Encoded": False,
    }


def _definition(*, sections, **root):
    doc = {
        "schemaVersion": "1",
        "entityTypeId": "person",
        "scope": "tenant",
        "header": {"titleBinding": "name"},
        "sections": sections,
    }
    doc.update(root)
    return doc


MINE = _definition(sections=[{"id": "s", "component": "metadata-table", "bindings": ["name"]}])
THEIRS = _definition(
    sections=[
        {"id": "s", "component": "metadata-table", "bindings": ["name", "nickname"]},
        {"id": "new", "component": "timeline", "bindings": []},
    ]
)


def _views_repo():
    from infra.views_repository import ViewsRepository

    return ViewsRepository()


def _publish(entity_type_id="person", *, definition=None, partition=_TENANT_A):
    from domain.view_definitions import build_active_row

    _views_repo().put_active(
        partition,
        entity_type_id,
        build_active_row(
            entity_type_id=entity_type_id,
            scope="tenant",
            definition=definition or MINE,
            version=1,
            published_by="user-1",
            published_at="2026-08-14T00:00:00Z",
        ),
    )


def _save_draft(entity_type_id="person", *, definition=None, partition=_TENANT_A):
    from domain.view_definitions import build_draft_row

    _views_repo().put_draft(
        partition,
        entity_type_id,
        build_draft_row(
            entity_type_id=entity_type_id,
            scope="tenant",
            definition=definition or MINE,
            revision=1,
            actor="user-1",
            now="2026-08-14T00:00:00Z",
        ),
        expected_revision=None,
    )


def _get(views_handler, lambda_context, **kwargs) -> dict:
    response = views_handler(_event(**kwargs), lambda_context)
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])["data"]


class TestTheComparand:
    def test_the_active_view_is_compared_when_there_is_one(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        data = _get(views_handler, lambda_context)
        assert data["comparand"] == "active"
        assert data["hasDraft"] is False

    def test_the_draft_is_compared_only_when_there_is_no_active(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """A type whose view was never published: the draft IS the tenant's only
        version of it, so a diff against it is the only diff available."""
        stub_templates(currency=_update_available(), body=THEIRS)
        _save_draft()
        data = _get(views_handler, lambda_context)
        assert data["comparand"] == "draft"
        assert "diff" in data

    def test_a_type_with_both_compares_the_active_one(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """ "My customized view" is what consumers are served; a draft's diff would
        describe a state nobody has."""
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        _save_draft(definition=_definition(sections=[]))
        data = _get(views_handler, lambda_context)
        assert data["comparand"] == "active"
        assert data["hasDraft"] is True

    def test_a_type_with_neither_says_so_and_computes_no_diff(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        data = _get(views_handler, lambda_context)
        assert data["comparand"] == "none"
        assert "diff" not in data
        # The body IS still fetched, and that is not waste: the offer itself depends on
        # what the body says (scope, required variables), so a decision made without it
        # would promise an import the write path refuses. What is absent is the diff —
        # there is nothing of the tenant's to compare against.
        assert data["reAdopt"]["available"] is True


class TestTheDiff:
    def test_it_renders_in_editor_vocabulary_never_raw_json(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        entries = _get(views_handler, lambda_context)["diff"]["entries"]
        kinds = {(entry["kind"], entry["change"]) for entry in entries}
        assert ("section", "added") in kinds
        assert ("binding", "added") in kinds
        # Every entry is addressable and named; none carries a serialised document.
        for entry in entries:
            assert entry["path"]
            assert entry["label"]

    def test_the_counts_block_summarises_without_re_walking(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        counts = _get(views_handler, lambda_context)["diff"]["counts"]
        assert set(counts) == {"added", "removed", "changed"}
        assert counts["added"] == 2
        assert counts["removed"] == 0

    def test_the_release_body_is_fetched_at_the_named_newest_version(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Not "the latest, whatever it is": the version the currency answer named is
        the one the re-adopt decision authorised."""
        fake = stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        _get(views_handler, lambda_context)
        assert fake.body_calls == [
            {
                "plane": "resource",
                "entry_id": "person-entity-view",
                "version": "1.1.0",
                "tenant_id": _TENANT_A,
            }
        ]

    def test_identical_documents_yield_an_empty_diff_not_an_absent_one(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Present-and-empty means "these agree" — a real, useful answer."""
        stub_templates(currency=_update_available(), body=MINE)
        _publish()
        data = _get(views_handler, lambda_context)
        assert data["diff"]["entries"] == []

    def test_an_unreadable_release_body_omits_the_diff_AND_withdraws_the_offer(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Absent, NOT empty — and no longer an offer either.

        An empty diff here would say "nothing would change" while the same response
        offered a re-adopt that changes something. And an unreadable body means the
        offer itself is unverified: the write path refuses platform-scope sources and
        unsupplied variables, both of which are facts about the body. Refusing is the
        same principle ``unsupportedSourcePlane`` states — naming the limit beats a
        blind action.
        """
        stub_templates(currency=_update_available(), body=None)
        _publish()
        data = _get(views_handler, lambda_context)
        assert "diff" not in data
        assert data["reAdopt"]["available"] is False
        assert data["reAdopt"]["reasonKey"] == "releaseUnreadable"
        assert "entryId" not in data["reAdopt"]

    def test_a_text_release_body_omits_the_diff(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body="# not a view definition")
        _publish()
        assert "diff" not in _get(views_handler, lambda_context)

    def test_diff_keys_survive_the_camel_boundary_unchanged(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The response envelope camelCases every dict key recursively. The diff's
        vocabulary is single lowercase words precisely so it passes through, and its
        authored content lives in VALUES. Asserted rather than assumed."""
        theirs = _definition(
            sections=[
                {
                    "id": "s",
                    "component": "metadata-table",
                    "bindings": ["name"],
                    "placement": {"snake_case_option": "on"},
                }
            ]
        )
        stub_templates(currency=_update_available(), body=theirs)
        _publish()
        entries = _get(views_handler, lambda_context)["diff"]["entries"]
        by_path = {entry["path"]: entry for entry in entries}
        # The authored key survives inside the path VALUE …
        assert "sections.0.placement.snake_case_option" in by_path
        # … and as the label, which is the leaf's own key.
        assert by_path["sections.0.placement.snake_case_option"]["label"] == "snake_case_option"


class TestWhenTheDiffIsAttempted:
    def test_a_current_source_computes_no_diff(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Nothing newer exists to compare against, and fetching the body the tenant
        already runs would spend a call to render an empty panel."""
        fake = stub_templates(currency=_update_available(currency="current"), body=THEIRS)
        _publish()
        data = _get(views_handler, lambda_context)
        assert "diff" not in data
        assert fake.body_calls == []
        assert data["reAdopt"]["reasonKey"] == "alreadyCurrent"

    def test_a_draft_blocks_re_adopt_but_the_diff_is_still_shown(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The one refusal that still computes a diff: the obstacle is removable, and
        the diff is exactly what tells the admin whether clearing it is worth it."""
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        _save_draft(definition=_definition(sections=[]))
        data = _get(views_handler, lambda_context)
        assert data["reAdopt"]["available"] is False
        assert data["reAdopt"]["reasonKey"] == "draftInProgress"
        assert data["diff"]["counts"]["added"] == 2

    def test_a_deprecated_source_computes_no_diff_and_explains(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        fake = stub_templates(
            currency=SourceUpdateAvailability(
                currency="deprecated", plane="resource", entry_id="person-entity-view"
            ),
            body=THEIRS,
        )
        _publish()
        data = _get(views_handler, lambda_context)
        assert data["currency"]["currency"] == "deprecated"
        assert data["reAdopt"] == {"available": False, "reasonKey": "sourceDeprecated"}
        assert "diff" not in data
        assert fake.body_calls == []

    def test_an_unreachable_templates_service_is_unknown_not_current(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The failure that must never look reassuring."""
        fake = stub_templates(currency=None)
        _publish()
        data = _get(views_handler, lambda_context)
        assert data["currency"] == {"currency": "unknown"}
        assert data["reAdopt"]["reasonKey"] == "currencyUnknown"
        assert fake.body_calls == []

    def test_a_locally_authored_view_reports_no_lineage(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=SourceUpdateAvailability(currency="none"))
        _publish()
        data = _get(views_handler, lambda_context)
        assert data["currency"]["currency"] == "none"
        assert data["reAdopt"]["reasonKey"] == "noLineage"


class TestTheReAdoptDecision:
    def test_an_available_decision_ships_the_import_coordinates(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        assert _get(views_handler, lambda_context)["reAdopt"] == {
            "available": True,
            "plane": "resource",
            "entryId": "person-entity-view",
            "version": "1.1.0",
            # Present and EMPTY: this release declares no variables. An absent key
            # would make that indistinguishable from "nobody resolved them", which is
            # what decides whether the import can succeed.
            "variables": {},
        }

    def test_a_refusal_ships_no_coordinates(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        _save_draft(definition=_definition(sections=[]))
        decision = _get(views_handler, lambda_context)["reAdopt"]
        assert "entryId" not in decision
        assert "version" not in decision
        assert "variables" not in decision

    def test_a_platform_scope_release_is_refused_because_the_write_path_would_refuse_it(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Five of the nine shipped entity-view releases are platform seeds.

        A tenant-initiated create of a platform-scope view is refused by the
        service-write-only fence (ENTITYVIEW-005) — AFTER the import job has been
        submitted and accepted. Offering it is the never-false-flag rule broken in the
        affirmative direction, which is the same defect as drawing a failed read as
        ``current`` and is caught here instead.
        """
        stub_templates(
            currency=_update_available(), body=_definition(sections=[], scope="platform")
        )
        _publish()
        decision = _get(views_handler, lambda_context)["reAdopt"]
        assert decision["available"] is False
        assert decision["reasonKey"] == "platformScopeSource"
        assert "entryId" not in decision

    def test_an_archetype_placeholder_this_domain_can_fill_is_filled(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """``${entity_type_id}`` is the one variable the four shipped archetypes declare,
        and the type being re-adopted is exactly its value. Resolving it here is what
        makes the offer real; shipping the value is what makes the import write the
        document the admin was shown."""
        stub_templates(
            currency=_update_available(),
            body=_definition(sections=[], entityTypeId="${entity_type_id}"),
        )
        _publish()
        data = _get(views_handler, lambda_context)
        assert data["reAdopt"]["available"] is True
        assert data["reAdopt"]["variables"] == {"entity_type_id": "person"}
        # And the diff does NOT report a phantom change on the substituted field: the
        # tenant's stored document was written from a substituted body, so diffing it
        # against the raw one reported ``~ OPTION entityTypeId theirs='${…}'`` on every
        # archetype-derived view — a change that does not exist, in a value that is a
        # raw internal.
        paths = [entry["path"] for entry in data["diff"]["entries"]]
        assert "entityTypeId" not in paths

    def test_a_placeholder_this_domain_cannot_fill_withdraws_the_offer(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The values are a person's answers (the wizard collects them), not
        something a management surface may invent — and an import missing them fails
        substitution (TEMPLATE-013) after submission."""
        stub_templates(
            currency=_update_available(),
            body=_definition(sections=[], header={"titleBinding": "${title_field}"}),
        )
        _publish()
        decision = _get(views_handler, lambda_context)["reAdopt"]
        assert decision["available"] is False
        assert decision["reasonKey"] == "variablesRequired"


class TestAccessAndIsolation:
    def test_the_currency_read_is_scoped_to_the_caller_tenant(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Lineage is tenant-partitioned in Templates; asking as anyone else would
        answer about someone else's imports."""
        fake = stub_templates(currency=_update_available(), body=THEIRS)
        _publish()
        _get(views_handler, lambda_context)
        assert fake.currency_calls == [(["person"], _TENANT_A)]

    def test_another_tenants_view_is_not_readable(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        _publish(partition=_TENANT_A)
        data = _get(views_handler, lambda_context, tenant_id="tenant-b")
        # No row in tenant-b's partition, so there is nothing to compare.
        assert data["comparand"] == "none"

    def test_read_permission_is_required(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates(currency=_update_available(), body=THEIRS)
        response = views_handler(_event(permissions="entities:read"), lambda_context)
        assert response["statusCode"] == 403
