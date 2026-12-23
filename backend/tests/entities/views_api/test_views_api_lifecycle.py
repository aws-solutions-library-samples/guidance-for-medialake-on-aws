"""Route tests for the view lifecycle verbs — moto-backed, full stack.

Every test drives the REAL Lambda entry (`api_middleware` → resolver → route →
repository → moto DynamoDB TransactWriteItems). Covers:
the atomic publish (VERSION mint + ACTIVE swap + draft consumption, crash
window pinned at the route level), supersede event content including SYSTEM
suppression, rollback re-promotion + re-validation, archive re-resolve
semantics, the ``entity-views:publish`` RBAC gate on all three verbs, the
``nextVersion`` draft read model, delete-stays-draft-only, and the list
filter (VERSION rows never thin pages).

Events are captured by monkeypatching each route module's ``publish_event``
(the established pattern — the dataclass instance is asserted directly).

"""

import json
from dataclasses import asdict

import boto3
import pytest
from infra.repositories import SYSTEM_TENANT_ID
from moto import mock_aws

from shared_utilities.system_identity import SYSTEM_INSTALLER_SERVICE_ID, SYSTEM_INSTALLER_USER_ID

VIEWS_TABLE = "test-entity-views-table"
ENTITIES_TABLE = "test-entities-table"

_TENANT_A = "tenant-a"
_TENANT_B = "tenant-b"
_ALL_PERMS = "entity-views:create,entity-views:update,entity-views:delete,entity-views:publish"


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
    """Moto-backed entity-views + entities tables with a seeded type catalog."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_pk_sk_table(ddb, VIEWS_TABLE)
        _create_pk_sk_table(ddb, ENTITIES_TABLE)

        import infra.repositories as _entities_repo_mod
        import infra.views_repository as _views_repo_mod

        _entities_repo_mod._dynamodb_resource = None
        _views_repo_mod._dynamodb_resource = None
        _views_repo_mod._ll_client = None

        repo = _entities_repo_mod.EntityRepository()
        repo.upsert_entity_type(
            SYSTEM_TENANT_ID, "sch-person", slug="person", display_name="Person", origin="system"
        )
        repo.upsert_entity_type(
            _TENANT_A, "sch-character", slug="character", display_name="Character"
        )

        yield ddb

        _entities_repo_mod._dynamodb_resource = None
        _views_repo_mod._dynamodb_resource = None
        _views_repo_mod._ll_client = None


@pytest.fixture
def captured_events(views_modules, monkeypatch):
    """Capture the lifecycle event dataclasses each route hands publish_event."""
    events: list = []

    def _capture(event, **_kwargs):
        events.append(event)
        return "evt-test"

    for module_name in ("publish_view", "archive_view", "rollback_view"):
        monkeypatch.setattr(views_modules[module_name], "publish_event", _capture)
    return events


def _event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    tenant_id: str = _TENANT_A,
    user_id: str = "user-1",
    permissions: str = _ALL_PERMS,
    principal_type: str | None = None,
    principal_id: str | None = None,
    query: dict | None = None,
) -> dict:
    claims = {"custom:tenant_id": tenant_id, "sub": user_id}
    if permissions:
        claims["custom:permissions"] = permissions
    if principal_type:
        claims["principalType"] = principal_type
    if principal_id:
        claims["principalId"] = principal_id
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": claims},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _definition(entity_type_id: str = "person", **overrides) -> dict:
    definition = {
        "schemaVersion": "1",
        "entityTypeId": entity_type_id,
        "scope": "tenant",
        "header": {"titleBinding": "name"},
        "sections": [
            {"id": "sec-meta", "component": "metadata-table", "placement": {"rail": True}}
        ],
    }
    definition.update(overrides)
    return definition


def _body(response) -> dict:
    return json.loads(response["body"])


def _create_draft(views_handler, lambda_context, entity_type_id="person", **event_kwargs):
    response = views_handler(
        _event("POST", "/entity-views", body=_definition(entity_type_id), **event_kwargs),
        lambda_context,
    )
    assert response["statusCode"] == 201, response["body"]
    return response


def _publish(views_handler, lambda_context, entity_type_id="person", **event_kwargs):
    return views_handler(
        _event("POST", f"/entity-views/{entity_type_id}/publish", **event_kwargs),
        lambda_context,
    )


def _views_table():
    return boto3.resource("dynamodb", region_name="us-east-1").Table(VIEWS_TABLE)


def _seed_row(tenant_id: str, sk: str, **attrs) -> None:
    _views_table().put_item(Item={"PK": f"TENANT#{tenant_id}", "SK": sk, **attrs})


class TestPublish:
    def test_publish_happy_path(self, tables, views_handler, lambda_context, captured_events):
        """One transaction — VERSION minted, ACTIVE swapped with embedded
        snapshot, draft consumed; the event carries identifiers only."""
        _create_draft(views_handler, lambda_context, user_id="alice")

        response = _publish(views_handler, lambda_context, user_id="paula")

        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data == {"entityTypeId": "person", "scope": "tenant", "version": 1}

        # VERSION row minted (immutable history) with publish provenance + record.
        version_item = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#VERSION#1"}
        )["Item"]
        assert version_item["row_kind"] == "VERSION"
        assert version_item["created_by"] == "paula"
        assert version_item["editors"] == ["alice"]
        assert version_item["generation_provenance"] == "blank"
        assert version_item["definition"]["entityTypeId"] == "person"

        # ACTIVE pointer embeds the published body snapshot.
        active_item = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )["Item"]
        assert int(active_item["version"]) == 1
        assert active_item["published_by"] == "paula"
        assert active_item["definition"] == version_item["definition"]

        # The draft was consumed by the publish.
        detail = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert _body(detail)["data"].get("draft") is None
        assert _body(detail)["data"]["active"]["version"] == 1

        # Event: identifiers only, no supersede fields on a first publish.
        assert len(captured_events) == 1
        event = captured_events[0]
        assert event.detail_type == "EntityViewPublished"
        assert event.source == "media-lake.entities"
        detail = asdict(event)
        assert detail["tenant_id"] == _TENANT_A
        assert detail["entity_type_id"] == "person"
        assert detail["scope"] == "tenant"
        assert detail["version"] == 1
        assert detail["performed_by"] == "paula"
        assert "superseded_version" not in detail
        assert "superseded_author" not in detail
        assert "definition" not in detail  # NEVER bodies on the bus

    def test_publish_without_draft_is_006(
        self, tables, views_handler, lambda_context, captured_events
    ):
        response = _publish(views_handler, lambda_context)

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"
        assert captured_events == []

    def test_double_publish_is_006_and_leaves_published_state(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """The first publish consumed the draft; the second finds none."""
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200

        response = _publish(views_handler, lambda_context)

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"
        assert len(captured_events) == 1  # only the first publish emitted

    def test_publish_structurally_invalid_draft_is_001_and_transacts_nothing(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """A stored draft that fails validation refuses the publish BEFORE the
        transaction — no VERSION, no ACTIVE, draft intact, no event."""
        _seed_row(
            _TENANT_A,
            "VIEW#person#DRAFT",
            row_kind="DRAFT",
            entity_type_id="person",
            scope="tenant",
            revision=1,
            definition={"entityTypeId": "person"},  # missing schemaVersion etc.
            created_by="alice",
            updated_by="alice",
        )

        response = _publish(views_handler, lambda_context)

        assert response["statusCode"] == 400
        assert _body(response)["error"]["code"] == "ENTITYVIEW-001"
        table = _views_table()
        assert "Item" not in table.get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#VERSION#1"}
        )
        assert "Item" not in table.get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )
        assert "Item" in table.get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#DRAFT"}
        )
        assert captured_events == []

    def test_supersede_carries_prior_version_and_author(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """The second publish names what it replaced and who published it."""
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context, user_id="paula")["statusCode"] == 200
        _create_draft(views_handler, lambda_context, user_id="quinn")

        response = _publish(views_handler, lambda_context, user_id="quinn")

        assert response["statusCode"] == 200
        assert _body(response)["data"]["version"] == 2
        detail = asdict(captured_events[-1])
        assert detail["version"] == 2
        assert detail["superseded_version"] == 1
        assert detail["superseded_author"] == "paula"  # prior VERSION row's created_by

    def test_publish_requires_publish_permission(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """An update-only editor can save drafts but never ship them."""
        _create_draft(views_handler, lambda_context)

        response = _publish(
            views_handler,
            lambda_context,
            permissions="entity-views:create,entity-views:update,entity-views:delete",
        )

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-009"
        assert captured_events == []

    def test_publish_only_grant_suffices(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = _publish(views_handler, lambda_context, permissions="entity-views:publish")

        assert response["statusCode"] == 200


class TestSystemPartitionPublish:
    """SYSTEM-partition lifecycle writes: service-only, events page nobody."""

    @staticmethod
    def _seed_system_draft_and_active() -> None:
        definition = _definition()
        _seed_row(
            SYSTEM_TENANT_ID,
            "VIEW#person#DRAFT",
            row_kind="DRAFT",
            entity_type_id="person",
            scope="platform",
            revision=1,
            definition=definition,
            created_by="system-installer",
            updated_by="system-installer",
        )
        _seed_row(
            SYSTEM_TENANT_ID,
            "VIEW#person#VERSION#1",
            row_kind="VERSION",
            entity_type_id="person",
            scope="platform",
            version=1,
            definition=definition,
            created_by="system-installer",
        )
        _seed_row(
            SYSTEM_TENANT_ID,
            "VIEW#person#ACTIVE",
            row_kind="ACTIVE",
            entity_type_id="person",
            scope="platform",
            version=1,
            definition=definition,
        )

    def test_service_principal_system_publish_suppresses_superseded_author(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """SYSTEM/installer publishes carry NO superseded_author — even on
        supersede (hydration re-publishes never page anyone)."""
        self._seed_system_draft_and_active()

        response = _publish(
            views_handler,
            lambda_context,
            tenant_id=SYSTEM_TENANT_ID,
            user_id=SYSTEM_INSTALLER_USER_ID,
            principal_type="service",
            principal_id=SYSTEM_INSTALLER_SERVICE_ID,
            permissions="entity-views:publish",
        )

        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data["scope"] == "platform"  # store vocab never leaks
        assert data["version"] == 2
        detail = asdict(captured_events[-1])
        assert detail["tenant_id"] == SYSTEM_TENANT_ID
        assert detail["scope"] == "platform"
        assert detail["superseded_version"] == 1  # the identifier still rides
        assert "superseded_author" not in detail
        assert detail["performed_by"] == "system-installer"

    @pytest.mark.parametrize(
        "path,body",
        [
            ("/entity-views/person/publish", None),
            ("/entity-views/person/archive", None),
            ("/entity-views/person/rollback", {"version": 1}),
        ],
        ids=["publish", "archive", "rollback"],
    )
    def test_jwt_caller_cannot_lifecycle_write_the_system_partition(
        self, tables, views_handler, lambda_context, captured_events, path, body
    ):
        """The SYSTEM-partition fence holds for ALL THREE verbs: a JWT caller whose
        tenant id IS the SYSTEM partition gets the same typed rejection as
        create/update (``require_partition_writable``)."""
        self._seed_system_draft_and_active()

        response = views_handler(
            _event(
                "POST",
                path,
                body=body,
                tenant_id=SYSTEM_TENANT_ID,
                permissions="entity-views:publish",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"
        assert captured_events == []

    def test_service_principal_can_archive_the_system_partition(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """A SigV4 service principal passes the fence on archive — the verb
        reaches full success against the seeded SYSTEM ACTIVE."""
        self._seed_system_draft_and_active()

        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/archive",
                tenant_id=SYSTEM_TENANT_ID,
                user_id=SYSTEM_INSTALLER_USER_ID,
                principal_type="service",
                principal_id=SYSTEM_INSTALLER_SERVICE_ID,
                permissions="entity-views:publish",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data["scope"] == "platform"
        assert data["version"] == 1
        detail = asdict(captured_events[-1])
        assert detail["tenant_id"] == SYSTEM_TENANT_ID
        assert detail["performed_by"] == "system-installer"

    def test_service_principal_can_rollback_the_system_partition(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """A SigV4 service principal passes the fence on rollback — the verb
        reaches full success against the seeded SYSTEM VERSION#1."""
        self._seed_system_draft_and_active()

        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/rollback",
                body={"version": 1},
                tenant_id=SYSTEM_TENANT_ID,
                user_id=SYSTEM_INSTALLER_USER_ID,
                principal_type="service",
                principal_id=SYSTEM_INSTALLER_SERVICE_ID,
                permissions="entity-views:publish",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data["scope"] == "platform"
        assert data["version"] == 1
        detail = asdict(captured_events[-1])
        assert detail["tenant_id"] == SYSTEM_TENANT_ID
        assert detail["performed_by"] == "system-installer"

    def test_another_service_presenting_the_installer_id_is_fenced(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """Only the Templates service is the installer: any other service that names
        the installer as its acting user gets the JWT caller's rejection."""
        self._seed_system_draft_and_active()

        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/archive",
                tenant_id=SYSTEM_TENANT_ID,
                user_id=SYSTEM_INSTALLER_USER_ID,
                principal_type="service",
                principal_id="pipelines-api",
                permissions="entity-views:publish",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert captured_events == []


class TestRollback:
    def _publish_two_versions(self, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context, user_id="paula")["statusCode"] == 200
        _create_draft(views_handler, lambda_context, user_id="quinn")
        assert _publish(views_handler, lambda_context, user_id="quinn")["statusCode"] == 200

    def test_rollback_re_promotes_without_minting_a_version(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """The target body becomes the new ACTIVE snapshot; history is
        untouched (no VERSION#3) and the event names what was replaced."""
        self._publish_two_versions(views_handler, lambda_context)

        response = views_handler(
            _event("POST", "/entity-views/person/rollback", body={"version": 1}),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"] == {
            "entityTypeId": "person",
            "scope": "tenant",
            "version": 1,
        }
        active_item = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )["Item"]
        assert int(active_item["version"]) == 1
        # Rollback does NOT mint a new VERSION row.
        assert "Item" not in _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#VERSION#3"}
        )
        event = captured_events[-1]
        assert event.detail_type == "EntityViewRolledBack"
        detail = asdict(event)
        assert detail["version"] == 1
        assert detail["superseded_version"] == 2
        assert detail["superseded_author"] == "quinn"

    def test_rollback_to_the_active_version_is_a_deliberate_re_pin(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """By design, re-promoting the CURRENT version is allowed — ACTIVE
        still points at it with fresh published stamps, and the event carries
        version == superseded_version (the re-pin signature)."""
        self._publish_two_versions(views_handler, lambda_context)  # active = v2 by quinn

        response = views_handler(
            _event("POST", "/entity-views/person/rollback", body={"version": 2}, user_id="rita"),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"]["version"] == 2
        active_item = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )["Item"]
        assert int(active_item["version"]) == 2
        assert active_item["published_by"] == "rita"  # fresh stamps
        event = captured_events[-1]
        assert event.detail_type == "EntityViewRolledBack"
        detail = asdict(event)
        assert detail["version"] == 2
        assert detail["superseded_version"] == 2  # re-pin: same version replaced

    def test_rollback_to_missing_version_is_006(
        self, tables, views_handler, lambda_context, captured_events
    ):
        self._publish_two_versions(views_handler, lambda_context)

        response = views_handler(
            _event("POST", "/entity-views/person/rollback", body={"version": 9}),
            lambda_context,
        )

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"
        # The current ACTIVE is untouched.
        active_item = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )["Item"]
        assert int(active_item["version"]) == 2
        assert all(e.detail_type != "EntityViewRolledBack" for e in captured_events)

    def test_rollback_revalidates_the_target_structurally(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """A stored version whose body no longer passes the structural
        stage is refused (semantic validation is a separate stage)."""
        self._publish_two_versions(views_handler, lambda_context)
        _seed_row(
            _TENANT_A,
            "VIEW#person#VERSION#7",
            row_kind="VERSION",
            entity_type_id="person",
            scope="tenant",
            version=7,
            definition={"entityTypeId": "person", "sections": "not-a-list"},
            created_by="paula",
        )

        response = views_handler(
            _event("POST", "/entity-views/person/rollback", body={"version": 7}),
            lambda_context,
        )

        assert response["statusCode"] == 400
        assert _body(response)["error"]["code"] == "ENTITYVIEW-001"
        active_item = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )["Item"]
        assert int(active_item["version"]) == 2  # swap never happened
        assert all(e.detail_type != "EntityViewRolledBack" for e in captured_events)

    def test_rollback_requires_a_version_in_the_body(self, tables, views_handler, lambda_context):
        self._publish_two_versions(views_handler, lambda_context)

        response = views_handler(
            _event("POST", "/entity-views/person/rollback", body={}), lambda_context
        )

        assert response["statusCode"] == 400

    def test_rollback_requires_publish_permission(self, tables, views_handler, lambda_context):
        self._publish_two_versions(views_handler, lambda_context)

        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/rollback",
                body={"version": 1},
                permissions="entity-views:update",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403


class TestArchive:
    def test_archive_removes_active_and_type_re_resolves(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """Archive removes ACTIVE atomically; the type re-resolves
        (management GET has no active; history survives for rollback)."""
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200

        response = views_handler(_event("POST", "/entity-views/person/archive"), lambda_context)

        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"] == {
            "entityTypeId": "person",
            "scope": "tenant",
            "version": 1,
        }
        # Re-resolve semantics: the ACTIVE pointer is gone...
        assert "Item" not in _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )
        # ...and the management read now 404s (no draft either — consumed).
        detail = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert detail["statusCode"] == 404
        # History survives archive — rollback can re-promote.
        assert "Item" in _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#VERSION#1"}
        )
        event = captured_events[-1]
        assert event.detail_type == "EntityViewArchived"
        detail = asdict(event)
        assert detail["version"] == 1
        assert detail["tenant_id"] == _TENANT_A

    def test_archive_with_no_active_is_006(
        self, tables, views_handler, lambda_context, captured_events
    ):
        response = views_handler(_event("POST", "/entity-views/person/archive"), lambda_context)

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"
        assert captured_events == []

    def test_archive_then_rollback_re_promotes(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """Rollback after archive: re-promotion needs no prior ACTIVE."""
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200
        assert (
            views_handler(_event("POST", "/entity-views/person/archive"), lambda_context)[
                "statusCode"
            ]
            == 200
        )

        response = views_handler(
            _event("POST", "/entity-views/person/rollback", body={"version": 1}),
            lambda_context,
        )

        assert response["statusCode"] == 200
        detail = asdict(captured_events[-1])
        # Nothing was superseded — no prior ACTIVE existed after the archive.
        assert "superseded_version" not in detail
        assert "superseded_author" not in detail

    def test_archive_requires_publish_permission(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200

        response = views_handler(
            _event("POST", "/entity-views/person/archive", permissions="entity-views:update"),
            lambda_context,
        )

        assert response["statusCode"] == 403
        # The refused archive left the pointer in place.
        assert "Item" in _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )

    def test_publish_only_grant_can_archive_and_rollback(
        self, tables, views_handler, lambda_context
    ):
        """The lifecycle verbs are ONE authority: a publish-only grant works."""
        _create_draft(views_handler, lambda_context)
        assert (
            _publish(views_handler, lambda_context, permissions="entity-views:publish")[
                "statusCode"
            ]
            == 200
        )

        rollback = views_handler(
            _event(
                "POST",
                "/entity-views/person/rollback",
                body={"version": 1},
                permissions="entity-views:publish",
            ),
            lambda_context,
        )
        assert rollback["statusCode"] == 200

        archive = views_handler(
            _event("POST", "/entity-views/person/archive", permissions="entity-views:publish"),
            lambda_context,
        )
        assert archive["statusCode"] == 200


class TestVersionlessRows:
    """Hand-seeded/installer rows lacking ``version`` never produce
    contract-violating events (schema requires version >= 1) or 500s."""

    def test_archive_of_version_less_active_returns_200_and_emits_no_event(
        self, tables, views_handler, lambda_context, captured_events
    ):
        _seed_row(
            _TENANT_A,
            "VIEW#person#ACTIVE",
            row_kind="ACTIVE",
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
        )  # no version attribute at all

        response = views_handler(_event("POST", "/entity-views/person/archive"), lambda_context)

        assert response["statusCode"] == 200, response["body"]
        # Wire response still works (version 0 is NOT the event contract).
        assert _body(response)["data"]["version"] == 0
        assert captured_events == []  # no contract-violating event shipped
        assert "Item" not in _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )

    def test_version_less_version_row_never_500s_and_numbering_skips_it(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """A seeded VERSION row lacking a numeric version neither 500s the
        nextVersion read nor the publish, and numbering comes off the valid
        rows only."""
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200  # VERSION#1
        _seed_row(
            _TENANT_A,
            "VIEW#person#VERSION#legacy",
            row_kind="VERSION",
            entity_type_id="person",
            definition=_definition(),
        )  # no version attribute at all
        _create_draft(views_handler, lambda_context)

        detail = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert detail["statusCode"] == 200, detail["body"]
        assert _body(detail)["data"]["draft"]["nextVersion"] == 2

        response = _publish(views_handler, lambda_context)
        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"]["version"] == 2


class TestDeleteStaysDraftOnly:
    """Publish/archive interplay: there is NO delete route for ACTIVE —
    archive is the verb. DELETE /draft never touches published state."""

    def test_delete_after_publish_is_404_and_active_survives(
        self, tables, views_handler, lambda_context
    ):
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200

        response = views_handler(_event("DELETE", "/entity-views/person/draft"), lambda_context)

        assert response["statusCode"] == 404  # draft was consumed by publish
        table = _views_table()
        assert "Item" in table.get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )
        assert "Item" in table.get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#VERSION#1"}
        )

    def test_delete_of_a_new_draft_leaves_active_and_history(
        self, tables, views_handler, lambda_context
    ):
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200
        _create_draft(views_handler, lambda_context)

        response = views_handler(_event("DELETE", "/entity-views/person/draft"), lambda_context)

        assert response["statusCode"] == 204
        table = _views_table()
        assert "Item" in table.get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )
        assert "Item" in table.get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#VERSION#1"}
        )


class TestNextVersion:
    def test_draft_detail_carries_next_version(self, tables, views_handler, lambda_context):
        """The "Draft vN" read model: latest published + 1."""
        _create_draft(views_handler, lambda_context)
        assert _publish(views_handler, lambda_context)["statusCode"] == 200
        _create_draft(views_handler, lambda_context)

        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["draft"]["nextVersion"] == 2
        # version stays the lifecycle number; revision stays the occ token.
        assert data["draft"]["revision"] == 1
        assert data["active"]["version"] == 1

    def test_never_published_draft_is_next_version_1(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)

        assert _body(response)["data"]["draft"]["nextVersion"] == 1


class TestListFilterF5:
    def test_version_rows_never_thin_list_pages(self, tables, views_handler, lambda_context):
        """Internal row kinds are filtered server-side; walking cursor
        pages surfaces every DRAFT/ACTIVE row and nothing else."""
        _create_draft(views_handler, lambda_context, "character")
        _create_draft(views_handler, lambda_context, "person")
        # Seed a pile of internal rows that sort between the listed ones.
        for n in range(1, 9):
            _seed_row(
                _TENANT_A,
                f"VIEW#character#VERSION#{n}",
                row_kind="VERSION",
                entity_type_id="character",
                version=n,
            )
        _seed_row(_TENANT_A, "VIEW#character#FLAGS", row_kind="FLAGS", entity_type_id="character")
        _seed_row(_TENANT_A, "VIEW#character#WIZARD", row_kind="WIZARD", entity_type_id="character")

        statuses: list[tuple[str, str]] = []
        cursor = None
        for _ in range(20):
            query = {"pageSize": "2"}
            if cursor:
                query["cursor"] = cursor
            response = views_handler(_event("GET", "/entity-views", query=query), lambda_context)
            assert response["statusCode"] == 200
            data = _body(response)["data"]
            statuses.extend((i["entityTypeId"], i["status"]) for i in data["items"])
            if not data["pagination"]["hasMore"]:
                break
            cursor = data["pagination"]["nextCursor"]
        else:
            pytest.fail("cursor walk did not terminate")

        assert sorted(statuses) == [("character", "draft"), ("person", "draft")]


# ---------------------------------------------------------------------------
# The platform-scope acceptance path, and the `?scope=` selector
# ---------------------------------------------------------------------------


_PLATFORM_QUERY = {"scope": "platform"}


def _service(**overrides) -> dict:
    """Event kwargs for **the deploy-time installer** — a SigV4 service principal whose
    acting user is the installer — in a REAL tenant.

    The tenant is real on purpose. The authorizer refuses a service call whose
    ``X-Tenant-ID`` is a reserved partition id, in any casing (``iam_strategy`` raises ``InvalidSignatureError`` for ``system``/``platform``),
    so no caller can reach the SYSTEM partition through its tenant header. That
    fence is what makes "service-write-only partition" enforceable, and it is why
    the platform partition needs an explicit selector at all.

    ``user_id`` is the installer's id and is **load-bearing**, which is a correction
    made in review. It was previously ``""``, so every service row in this file
    modelled the installer *by accident* and none modelled the other SigV4 caller that
    exists: the templates import engine signs every destination call **on the
    initiating user's behalf**, and the authorizer sets ``principalType=SERVICE``
    unconditionally for any SigV4 request. ``is_service`` alone therefore admitted
    every tenant editor who clicked Import on a ``scope: platform`` resource — they
    created, published and archived ``TENANT#SYSTEM`` with their own id stamped into
    ``created_by``. Use :func:`_service_on_behalf_of` for that identity; it must be
    refused everywhere this one is admitted.
    """
    return {
        "tenant_id": _TENANT_A,
        "user_id": SYSTEM_INSTALLER_USER_ID,
        "principal_type": "service",
        "principal_id": "templates-service",
        **overrides,
    }


def _service_on_behalf_of(user_id: str = "tenant-editor-42", **overrides) -> dict:
    """A SigV4 service principal acting for a HUMAN — the import engine's identity.

    Indistinguishable from the installer by ``principal_type``, and that is the whole
    point: the transport is the same, the identity is not. Every platform-scope surface
    must refuse this with ``ENTITYVIEW-005``.
    """
    return _service(user_id=user_id, **overrides)


class TestPlatformScopeAcceptance:
    """The definition-carrying half: ``scope: platform`` in the body.

    The routes first refused ALL platform-scope writes; seeding opens exactly one door — the
    SigV4 service principal — and the negative half is an AC deliverable, not a
    nicety.
    """

    def test_a_service_principal_may_create_a_platform_scope_draft(
        self, tables, views_handler, lambda_context
    ):
        response = views_handler(
            _event(
                "POST",
                "/entity-views",
                body=_definition("person", scope="platform"),
                **_service(),
            ),
            lambda_context,
        )
        assert response["statusCode"] == 201, response["body"]
        assert _body(response)["data"]["scope"] == "platform"
        # It landed in the RESERVED partition, not the caller's own — which is the
        # only reason every tenant can resolve it at rung 2.
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#DRAFT"})
            .get("Item")
            is not None
        )
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#DRAFT"})
            .get("Item")
            is None
        )

    def test_a_jwt_caller_holding_the_permission_is_still_refused(
        self, tables, views_handler, lambda_context
    ):
        """The permission is not the gate — the principal type is. A JWT caller with
        ``entity-views:create`` gets ENTITYVIEW-005, which is the whole point of the
        SigV4 door being the only door."""
        response = views_handler(
            _event(
                "POST",
                "/entity-views",
                body=_definition("person", scope="platform"),
                permissions="entity-views:create",
            ),
            lambda_context,
        )
        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#DRAFT"})
            .get("Item")
            is None
        )

    def test_tenant_scope_writes_are_untouched(self, tables, views_handler, lambda_context):
        """The mutation guard on the gate edit: relaxing the platform branch must
        not relax the ordinary path a JWT editor uses every day."""
        response = views_handler(
            _event("POST", "/entity-views", body=_definition("person")), lambda_context
        )
        assert response["statusCode"] == 201, response["body"]
        assert _body(response)["data"]["scope"] == "tenant"


class TestTheScopeSelectorOnBodylessRoutes:
    """The bodyless half: publish/rollback/archive/delete-draft/get take no
    definition, so they derived their partition from the CALLER's tenant — and the
    caller's tenant can never be SYSTEM. ``?scope=platform`` is the selector.

    Without it, a hydration that created a platform draft and then called publish
    got ENTITYVIEW-006 ("no draft exists"), because publish looked in the
    installer's own partition. The create reached SYSTEM; the publish could not.
    """

    @staticmethod
    def _platform_draft() -> None:
        _seed_row(
            SYSTEM_TENANT_ID,
            "VIEW#person#DRAFT",
            row_kind="DRAFT",
            entity_type_id="person",
            scope="platform",
            revision=1,
            definition=_definition("person", scope="platform"),
            created_by="system-installer",
            updated_by="system-installer",
        )

    def test_publish_without_the_selector_cannot_find_the_platform_draft(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """The defect the selector exists for, pinned. This is the pre-1.16
        behaviour and it must stay the behaviour when no selector is sent."""
        self._platform_draft()
        response = views_handler(
            _event("POST", "/entity-views/person/publish", **_service()), lambda_context
        )
        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"
        assert captured_events == []

    def test_publish_with_the_selector_publishes_the_platform_seed(
        self, tables, views_handler, lambda_context, captured_events
    ):
        self._platform_draft()
        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                query=_PLATFORM_QUERY,
                **_service(),
            ),
            lambda_context,
        )
        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data == {"entityTypeId": "person", "scope": "platform", "version": 1}
        # VERSION#1 + ACTIVE in the reserved partition; the draft is consumed, which
        # is what makes the NEXT hydration a publish-new-version rather than an
        # in-place edit.
        table = _views_table()
        assert (
            int(
                table.get_item(
                    Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#ACTIVE"}
                )["Item"]["version"]
            )
            == 1
        )
        assert (
            table.get_item(Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#DRAFT"}).get(
                "Item"
            )
            is None
        )
        assert asdict(captured_events[-1])["tenant_id"] == SYSTEM_TENANT_ID

    @pytest.mark.parametrize(
        "method,path,body",
        [
            ("POST", "/entity-views/person/publish", None),
            ("POST", "/entity-views/person/archive", None),
            ("POST", "/entity-views/person/rollback", {"version": 1}),
            ("DELETE", "/entity-views/person/draft", None),
        ],
        ids=["publish", "archive", "rollback", "delete-draft"],
    )
    def test_a_jwt_caller_cannot_use_the_selector(
        self, tables, views_handler, lambda_context, captured_events, method, path, body
    ):
        """All four write verbs, one fence. A JWT caller holding the matching
        capability still gets ENTITYVIEW-005 — the selector is a partition selector,
        not a permission."""
        TestSystemPartitionPublish._seed_system_draft_and_active()
        response = views_handler(
            _event(
                method,
                path,
                body=body,
                query=_PLATFORM_QUERY,
                permissions=_ALL_PERMS,
            ),
            lambda_context,
        )
        assert response["statusCode"] == 403, response["body"]
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"
        assert captured_events == []
        # And nothing was removed: the fence runs before the repository call.
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#ACTIVE"})
            .get("Item")
            is not None
        )

    @pytest.mark.parametrize(
        "method,path,body",
        [
            ("POST", "/entity-views/person/archive", None),
            ("POST", "/entity-views/person/rollback", {"version": 1}),
            ("DELETE", "/entity-views/person/draft", None),
        ],
        ids=["archive", "rollback", "delete-draft"],
    )
    def test_a_service_principal_may_use_the_selector(
        self, tables, views_handler, lambda_context, captured_events, method, path, body
    ):
        TestSystemPartitionPublish._seed_system_draft_and_active()
        response = views_handler(
            _event(method, path, body=body, query=_PLATFORM_QUERY, **_service()),
            lambda_context,
        )
        expected = 204 if method == "DELETE" else 200
        assert response["statusCode"] == expected, response["body"]

    def test_delete_draft_without_the_selector_still_targets_the_callers_tenant(
        self, tables, views_handler, lambda_context
    ):
        """Absent selector = today's behaviour, byte for byte. The service
        principal's own partition has no draft, so this is a 404 — and crucially the
        platform draft is NOT the thing it deleted."""
        self._platform_draft()
        response = views_handler(
            _event("DELETE", "/entity-views/person/draft", **_service()), lambda_context
        )
        assert response["statusCode"] == 404
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#DRAFT"})
            .get("Item")
            is not None
        )

    @pytest.mark.parametrize("scope", ["platfrom", "PLATFORM", "system", "tenant "])
    def test_an_unrecognised_selector_is_refused_not_defaulted(
        self, tables, views_handler, lambda_context, captured_events, scope
    ):
        """A typo'd ``?scope=platfrom`` must NOT quietly publish the tenant's own
        copy. ENTITYVIEW-007 is the scope-vocabulary error the domain mapper already
        raises for the document path, so the two channels answer the same way.

        ``tenant `` (trailing space) is here because the selector is stripped before
        comparison, so a padded value resolves rather than 400s — and ``PLATFORM``
        is here because the vocabulary is case-SENSITIVE on the wire: the store
        spelling never leaks onto it.
        """
        TestSystemPartitionPublish._seed_system_draft_and_active()
        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                query={"scope": scope},
                **_service(),
            ),
            lambda_context,
        )
        if scope == "tenant ":
            # Stripped to `tenant` → the caller's own partition, which holds no
            # draft. Not a 400, and definitely not the platform copy.
            assert response["statusCode"] == 404
            assert _body(response)["error"]["code"] == "ENTITYVIEW-006"
        else:
            assert response["statusCode"] == 400, response["body"]
            assert _body(response)["error"]["code"] == "ENTITYVIEW-007"
        assert captured_events == []

    def test_the_get_read_is_not_write_fenced(self, tables, views_handler, lambda_context):
        """A tenant admin may introspect the platform default: resolution already
        serves them that body on every page open, so applying the write fence to the
        read would break rung-2 introspection while protecting nothing."""
        TestSystemPartitionPublish._seed_system_draft_and_active()
        response = views_handler(
            _event(
                "GET",
                "/entity-views/person",
                query=_PLATFORM_QUERY,
                permissions="entity-views:publish",
            ),
            lambda_context,
        )
        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data["active"]["version"] == 1
        assert data["draft"] is not None

    def test_the_get_read_without_the_selector_reads_the_callers_tenant(
        self, tables, views_handler, lambda_context
    ):
        TestSystemPartitionPublish._seed_system_draft_and_active()
        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"

    def test_a_tenant_copy_beside_a_platform_seed_is_untouched(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """The seed rule "never touches tenant copies" is STRUCTURAL, not a check: a seed
        writes ``scope: platform`` → ``TENANT#SYSTEM``; the tenant's own view is
        ``TENANT#<tenant>``. Different partition, different rows.

        Asserted with both present at once, then a full platform republish over the
        top: create → publish, with the selector, and the tenant's ACTIVE unchanged.
        """
        # The tenant's own published view.
        _create_draft(views_handler, lambda_context, user_id="tenant-editor")
        assert _publish(views_handler, lambda_context, user_id="tenant-editor")["statusCode"] == 200
        tenant_active_before = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )["Item"]

        # A full platform hydration over the top, as the installer.
        assert (
            views_handler(
                _event(
                    "POST",
                    "/entity-views",
                    body=_definition("person", scope="platform"),
                    **_service(),
                ),
                lambda_context,
            )["statusCode"]
            == 201
        )
        assert (
            views_handler(
                _event(
                    "POST",
                    "/entity-views/person/publish",
                    query=_PLATFORM_QUERY,
                    **_service(),
                ),
                lambda_context,
            )["statusCode"]
            == 200
        )

        tenant_active_after = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"}
        )["Item"]
        assert tenant_active_after == tenant_active_before
        assert tenant_active_after["published_by"] == "tenant-editor"

    def test_a_republish_mints_the_next_version_and_suppresses_the_supersede_author(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """Hydration's re-run, end to end on the destination's own routes: publish
        CONSUMES the draft, so the next hydration's create writes a fresh one and the
        publish mints VERSION#n+1. And the superseded-author field stays off the
        event, because a platform republish supersedes nobody's work."""
        for _ in range(2):
            assert (
                views_handler(
                    _event(
                        "POST",
                        "/entity-views",
                        body=_definition("person", scope="platform"),
                        **_service(),
                    ),
                    lambda_context,
                )["statusCode"]
                == 201
            )
            response = views_handler(
                _event(
                    "POST",
                    "/entity-views/person/publish",
                    query=_PLATFORM_QUERY,
                    **_service(),
                ),
                lambda_context,
            )
            assert response["statusCode"] == 200, response["body"]

        assert _body(response)["data"]["version"] == 2
        detail = asdict(captured_events[-1])
        assert detail["superseded_version"] == 1
        assert "superseded_author" not in detail


class TestGrouplessZonePlacementIsAuthorable:
    """Decision 2's payoff at the write boundary: a section can now state a zone
    without naming a group, which is what the Location reference composition needs
    and what the renderer's groupless page-level zone grid has always implemented.
    """

    @pytest.mark.parametrize(
        "placement", [{"zone": "a"}, {"zone": "b"}, {"span": 2}, {"zone": "b", "span": 1}]
    )
    def test_a_groupless_zone_placement_is_accepted(
        self, tables, views_handler, lambda_context, placement
    ):
        definition = _definition(
            "person",
            arrangement="stacked",
            sections=[{"id": "sec-map", "component": "map", "placement": placement}],
        )
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 201, response["body"]

    @pytest.mark.parametrize(
        "placement", [{}, {"rail": True, "zone": "b"}, {"zone": "d"}, {"rail": False}]
    )
    def test_the_relaxation_did_not_open_the_gate(
        self, tables, views_handler, lambda_context, placement
    ):
        """`oneOf`'s exactly-one rule still holds: branch 2 forbids ``rail`` and now
        requires at least one property, so the empty object and a rail/zone mix are
        both still refused."""
        definition = _definition(
            "person",
            sections=[{"id": "sec-map", "component": "map", "placement": placement}],
        )
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 400, response["body"]
        assert _body(response)["error"]["code"] == "ENTITYVIEW-001"


class TestTheImportEngineIdentityIsRefusedOnEveryPlatformSurface:
    """The fence must check the IDENTITY, not the transport.

    ``iam_strategy`` sets ``principalType=SERVICE`` **unconditionally** for any SigV4
    caller; the on-behalf-of user is resolved, intersected into the effective
    permissions, and stashed in ``metadata`` — it never touches ``principalType``. And
    the templates import engine signs every destination call on the initiating user's
    behalf by design (``Actor.for_user`` → ``X-On-Behalf-Of-User``).

    So ``is_service`` means *"arrived over SigV4"*, not *"is the installer"*, and a
    gate reading it as the latter admitted every tenant editor who clicked Import on a
    ``scope: platform`` resource — of which this story ships three in the
    tenant-importable catalog. Probed before the fix: create → 201, publish → 200,
    archive → 200, with ``created_by``/``published_by`` = the tenant user's own id.

    The suite could not see it because every service row modelled the installer: the
    shared ``_service()`` helper hardcoded ``user_id: ""``. These rows model the other
    identity, on all five surfaces, and each must be ``ENTITYVIEW-005``.
    """

    _ON_BEHALF_PERMS = (
        "entity-views:create,entity-views:update,entity-views:delete,entity-views:publish"
    )

    @staticmethod
    def _seed_platform_rows() -> None:
        definition = _definition("person", scope="platform")
        for sk, kind, extra in (
            ("VIEW#person#DRAFT", "DRAFT", {"revision": 1}),
            ("VIEW#person#VERSION#1", "VERSION", {"version": 1}),
            ("VIEW#person#ACTIVE", "ACTIVE", {"version": 1}),
        ):
            _seed_row(
                SYSTEM_TENANT_ID,
                sk,
                row_kind=kind,
                entity_type_id="person",
                scope="platform",
                definition=definition,
                created_by=SYSTEM_INSTALLER_USER_ID,
                updated_by=SYSTEM_INSTALLER_USER_ID,
                **extra,
            )

    def test_create_with_platform_scope_is_refused(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event(
                "POST",
                "/entity-views",
                body=_definition("person", scope="platform"),
                **_service_on_behalf_of(permissions=self._ON_BEHALF_PERMS),
            ),
            lambda_context,
        )
        assert response["statusCode"] == 403, response["body"]
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"
        # And nothing was written — the refusal is before the repository, not a
        # rollback after it.
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#DRAFT"})
            .get("Item")
            is None
        )

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("POST", "/entity-views/person/publish"),
            ("POST", "/entity-views/person/rollback"),
            ("POST", "/entity-views/person/archive"),
            ("DELETE", "/entity-views/person/draft"),
        ],
    )
    def test_the_bodyless_lifecycle_verbs_are_refused_with_the_selector(
        self, tables, views_handler, lambda_context, method, path
    ):
        """The selector is what makes the platform partition addressable at all, so it
        is exactly where this identity must be stopped."""
        self._seed_platform_rows()
        body = {"version": 1} if path.endswith("/rollback") else None
        response = views_handler(
            _event(
                method,
                path,
                body=body,
                query={"scope": "platform"},
                **_service_on_behalf_of(permissions=self._ON_BEHALF_PERMS),
            ),
            lambda_context,
        )
        assert response["statusCode"] == 403, response["body"]
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"
        # The platform ACTIVE survives — the archive/rollback did not land.
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#ACTIVE"})
            .get("Item")
            is not None
        )

    def test_the_installer_is_still_admitted_on_the_same_surfaces(
        self, tables, views_handler, lambda_context
    ):
        """The positive control. Without it, tightening the gate to refuse everything
        would satisfy every row above — which is how a fence becomes an outage.
        """
        response = views_handler(
            _event(
                "POST",
                "/entity-views",
                body=_definition("person", scope="platform"),
                **_service(),
            ),
            lambda_context,
        )
        assert response["statusCode"] == 201, response["body"]

        publish = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                query={"scope": "platform"},
                **_service(permissions="entity-views:publish"),
            ),
            lambda_context,
        )
        assert publish["statusCode"] == 200, publish["body"]
        assert _body(publish)["data"]["scope"] == "platform"

    def test_the_two_identities_are_indistinguishable_by_principal_type(self):
        """Why the fence cannot read ``principal_type``, stated as a fact about the
        fixtures rather than as prose: both are ``service``, and only ``user_id``
        differs. If a future change makes the installer distinguishable some other way,
        this row is where that should be recorded."""
        installer = _service()
        on_behalf = _service_on_behalf_of()
        assert installer["principal_type"] == on_behalf["principal_type"] == "service"
        assert installer["user_id"] == SYSTEM_INSTALLER_USER_ID
        assert on_behalf["user_id"] != SYSTEM_INSTALLER_USER_ID
        assert {k: v for k, v in installer.items() if k != "user_id"} == {
            k: v for k, v in on_behalf.items() if k != "user_id"
        }


# ---------------------------------------------------------------------------
# The semantic stage, wired at the route boundary
# ---------------------------------------------------------------------------


class TestTheSemanticStageIsWiredIntoEveryWritePath:
    """The validator is unit-tested exhaustively in
    ``tests/entities/domain/test_view_semantics.py``; these rows prove it is
    actually REACHED — from POST, from PUT, and from publish — and that its
    envelope arrives on the wire with the status, code and payload the editor
    branches on. A perfect validator nobody calls is the failure mode here.
    """

    @staticmethod
    def _codes(response) -> set[str]:
        return {e["code"] for e in _body(response)["error"]["details"]["errors"]}

    def test_create_refuses_a_semantically_invalid_definition_with_every_finding(
        self, tables, views_handler, lambda_context
    ):
        """422 / ENTITYVIEW-010 as the envelope, each rule as its own code inside.

        Two unrelated mistakes in one document — an inert ``relationshipProfile``
        on a ``field-group`` and a placement naming a group that was never declared
        — must both come back from one call, because the editor marks every
        failing control at once. (A ``timeline`` used to be the inert example; it now
        reads a profile as its relationship source.)
        """
        definition = _definition(
            "person",
            sections=[
                {
                    "id": "sec-time",
                    "component": "field-group",
                    "placement": {"group": "nope"},
                    "relationshipProfile": {"relationshipType": "appearsIn"},
                }
            ],
        )
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)

        assert response["statusCode"] == 422, response["body"]
        error = _body(response)["error"]
        assert error["code"] == "ENTITYVIEW-010"
        assert self._codes(response) == {"ENTITYVIEW-012", "ENTITYVIEW-013"}
        # Every finding is addressable and self-describing.
        by_code = {e["code"]: e for e in error["details"]["errors"]}
        assert by_code["ENTITYVIEW-012"]["field"] == "sections.0.relationshipProfile"
        assert by_code["ENTITYVIEW-013"]["field"] == "sections.0.placement.group"
        assert {e["severity"] for e in error["details"]["errors"]} == {"blocking"}
        # Nothing was written — the refusal is before the repository.
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#DRAFT"})
            .get("Item")
            is None
        )

    def test_update_draft_runs_the_same_gate(self, tables, views_handler, lambda_context):
        """PUT is the path the editor autosaves through, so it must not be a
        hole: one gate helper, both verbs."""
        _create_draft(views_handler, lambda_context)
        bad = _definition(
            "person",
            sections=[
                {
                    "id": "sec-time",
                    "component": "field-group",
                    "placement": {"rail": True},
                    "relationshipProfile": {"relationshipType": "appearsIn"},
                }
            ],
        )
        response = views_handler(
            _event("PUT", "/entity-views/person/draft", body={"revision": 1, "definition": bad}),
            lambda_context,
        )
        assert response["statusCode"] == 422, response["body"]
        assert _body(response)["error"]["code"] == "ENTITYVIEW-010"
        assert self._codes(response) == {"ENTITYVIEW-012"}
        # The good draft survived the refused write.
        stored = _views_table().get_item(
            Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#DRAFT"}
        )["Item"]
        assert stored["definition"]["sections"][0]["component"] == "metadata-table"

    def test_the_publish_only_rules_do_not_fire_on_save_but_do_on_publish(
        self, tables, views_handler, lambda_context
    ):
        """The split that makes the editor usable, proven from both sides in one
        row: a draft whose only visible section is chrome SAVES (an author
        mid-composition has not added content yet) and REFUSES to publish."""
        chrome_only = _definition(
            "person",
            sections=[
                {"id": "sec-launch", "component": "graph-launcher", "placement": {"rail": True}}
            ],
        )
        save = views_handler(_event("POST", "/entity-views", body=chrome_only), lambda_context)
        assert save["statusCode"] == 201, save["body"]

        publish = _publish(views_handler, lambda_context)
        assert publish["statusCode"] == 422, publish["body"]
        assert _body(publish)["error"]["code"] == "ENTITYVIEW-010"
        assert self._codes(publish) == {"ENTITYVIEW-025"}
        # No version was minted and no ACTIVE appeared.
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"})
            .get("Item")
            is None
        )

    def test_a_publishable_draft_still_publishes(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """The positive control for the gate. Without it, a gate that refused
        everything would satisfy every negative row above."""
        _create_draft(views_handler, lambda_context)
        response = _publish(views_handler, lambda_context)
        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"]["version"] == 1

    def test_rollback_is_deliberately_not_semantically_gated(
        self, tables, views_handler, lambda_context, captured_events
    ):
        """A stale rollback target "activates flagged, never silently".

        Refusing here would remove the operator's only recovery path from a bad
        publish — precisely when they need it. The flag is the drift plane's row; what
        the semantic gate owes is that rollback does not acquire a refusal it should not have.
        """
        _seed_row(
            _TENANT_A,
            "VIEW#person#VERSION#1",
            row_kind="VERSION",
            entity_type_id="person",
            scope="tenant",
            version=1,
            created_by="alice",
            definition=_definition(
                "person",
                sections=[
                    {
                        "id": "sec-time",
                        "component": "timeline",
                        "placement": {"rail": True},
                        "relationshipProfile": {"relationshipType": "appearsIn"},
                    }
                ],
            ),
        )
        response = views_handler(
            _event("POST", "/entity-views/person/rollback", body={"version": 1}), lambda_context
        )
        assert response["statusCode"] == 200, response["body"]
        assert (
            _views_table()
            .get_item(Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#ACTIVE"})
            .get("Item")
            is not None
        )

    def test_the_semantic_stage_runs_after_authz_and_after_structural(
        self, tables, views_handler, lambda_context
    ):
        """Ordering is a security property, not a preference: the semantic stage
        resolves the type catalog and a schema artifact, so a caller who is not
        allowed to write must be refused BEFORE it runs, and a payload that is
        not even well-formed must not spend a schema resolve."""
        semantically_bad = _definition(
            "person",
            sections=[
                {
                    "id": "sec-time",
                    "component": "timeline",
                    "placement": {"rail": True},
                    "relationshipProfile": {"relationshipType": "appearsIn"},
                }
            ],
        )
        unauthorized = views_handler(
            _event("POST", "/entity-views", body=semantically_bad, permissions="entity-views:read"),
            lambda_context,
        )
        assert unauthorized["statusCode"] == 403, unauthorized["body"]

        structurally_bad = dict(semantically_bad, sections="not-a-list")
        malformed = views_handler(
            _event("POST", "/entity-views", body=structurally_bad), lambda_context
        )
        assert malformed["statusCode"] == 400, malformed["body"]
        assert _body(malformed)["error"]["code"] == "ENTITYVIEW-001"


class TestUnresolvableFieldSetsAreNeverFalseFlagged:
    """The AC's "capped types are distinguished from drifted and never
    false-flagged", proven at the route boundary from BOTH sides.

    In this suite nothing serves a compiled artifact, so field resolution fails
    for real — which is exactly the capped/unresolvable posture. The same
    document must be accepted when the field set is unknown and refused when it
    is known, and the response must say which happened.
    """

    _TIMELINE_OVER_A_STRING = {
        "id": "sec-time",
        "component": "timeline",
        "placement": {"rail": True},
        "bindings": {"fields": ["name"]},
    }

    def test_field_rules_skip_when_the_field_set_cannot_be_resolved(
        self, tables, views_handler, lambda_context
    ):
        """A binding is never accused on incomplete information."""
        definition = _definition("person", sections=[self._TIMELINE_OVER_A_STRING])
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 201, response["body"]

    def test_the_same_document_is_refused_once_the_field_set_is_known(
        self, tables, views_handler, lambda_context, views_modules, monkeypatch
    ):
        """The other side of the skip: with an authoritative field set in hand,
        a timeline over a ``string`` is the mistake the rule exists for — it
        renders, and every marker lands wrong."""
        from domain.view_semantics import FieldSet

        monkeypatch.setattr(
            __import__("infra.semantic_resolution", fromlist=["_field_sets"]),
            "_field_sets",
            lambda tenant_id, entity_type_id: {
                entity_type_id: FieldSet(names=frozenset({"name"}), types={"name": "string"})
            },
        )
        definition = _definition("person", sections=[self._TIMELINE_OVER_A_STRING])
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)

        assert response["statusCode"] == 422, response["body"]
        details = _body(response)["error"]["details"]
        assert {e["code"] for e in details["errors"]} == {"ENTITYVIEW-022"}
        assert details["fieldSetResolved"] is True

    def test_the_response_says_whether_fields_were_actually_checked(
        self, tables, views_handler, lambda_context
    ):
        """``fieldSetResolved: false`` is what lets a client tell "clean" from
        "unchecked" — without it, silence is ambiguous."""
        definition = _definition(
            "person",
            sections=[
                {
                    "id": "sec-time",
                    "component": "timeline",
                    "placement": {"rail": True},
                    "relationshipProfile": {"relationshipType": "appearsIn"},
                }
            ],
        )
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 422, response["body"]
        assert _body(response)["error"]["details"]["fieldSetResolved"] is False


class TestAPlatformSeedIsNotRefusedForTenantImportedRelationshipTypes:
    """The regression this class exists for would have failed the DEPLOY.

    Both shipped platform seeds bind ``affiliatedWith`` / ``hasParticipant`` /
    ``shotAt``, and **none of those is system-seeded** — they are importable
    relationship-type resources, so a fresh account's SYSTEM partition holds only
    ``partOf``. Probed on a live account: all five exist with ``origin=tenant``,
    i.e. in tenant partitions the platform partition cannot read.

    So enforcing relationship EXISTENCE on a platform-scope write refuses the
    platform's own reference compositions, and deploy-time hydration (plus the
    6-hourly reconciliation sweep, whose alarm treats missing data as breaching)
    fails on every account. Absence in an incomplete catalog is not evidence.
    """

    _REL = "affiliatedWith"

    @staticmethod
    def _seed_definition(scope: str) -> dict:
        return _definition(
            "person",
            scope=scope,
            sections=[
                {
                    "id": "related-organizations",
                    "component": "relationship-list",
                    "placement": {"rail": True},
                    "relationshipProfile": {
                        "relationshipType": (
                            TestAPlatformSeedIsNotRefusedForTenantImportedRelationshipTypes._REL
                        )
                    },
                }
            ],
        )

    def test_the_installer_can_seed_a_platform_view_binding_an_unimported_type(
        self, tables, views_handler, lambda_context
    ):
        response = views_handler(
            _event("POST", "/entity-views", body=self._seed_definition("platform"), **_service()),
            lambda_context,
        )
        assert response["statusCode"] == 201, response["body"]

    def test_and_it_can_publish_it(self, tables, views_handler, lambda_context, captured_events):
        """The publish gate reads the same completeness answer off the partition,
        so the seed does not save-then-refuse-to-publish."""
        views_handler(
            _event("POST", "/entity-views", body=self._seed_definition("platform"), **_service()),
            lambda_context,
        )
        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                query={"scope": "platform"},
                **_service(permissions="entity-views:publish"),
            ),
            lambda_context,
        )
        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"]["scope"] == "platform"

    def test_the_identical_body_at_TENANT_scope_is_still_refused(
        self, tables, views_handler, lambda_context
    ):
        """The pin. A tenant view resolves against exactly the catalog this read
        returns, so there the absence IS the author's mistake — and without this
        row the relaxation above would have silently disabled ENTITYVIEW-019 for
        everyone."""
        response = views_handler(
            _event("POST", "/entity-views", body=self._seed_definition("tenant")), lambda_context
        )
        assert response["statusCode"] == 422, response["body"]
        details = _body(response)["error"]["details"]
        assert {e["code"] for e in details["errors"]} == {"ENTITYVIEW-019"}
        assert self._REL in details["errors"][0]["message"]


class TestEdgeMetadataIsCheckedOnTheWritePath:
    """ENTITYVIEW-028 end to end: the relationship schema's compiled artifact is
    resolved for the types a definition binds, and an ``edgeFields`` entry the edge
    does not carry is refused with the offending ENTRY addressed.

    Without a resolvable artifact the rule skips (the moto suite serves none), so
    the resolver is stubbed here — which is also what makes the skip row below a
    real proof rather than a coincidence.
    """

    @staticmethod
    def _definition(edge_fields: list[str]) -> dict:
        return _definition(
            "person",
            sections=[
                {
                    "id": "appearances",
                    "component": "relationship-table",
                    "placement": {"rail": True},
                    "relationshipProfile": {
                        "relationshipType": "appears-in",
                        "edgeFields": edge_fields,
                    },
                }
            ],
        )

    @pytest.fixture
    def declared_edges(self, tables, monkeypatch):
        """The projection row the type catalog needs, plus a resolvable artifact
        declaring exactly two edge properties."""
        import infra.repositories as _repo_mod
        import infra.schema_validator_adapter as adapter

        _repo_mod.EntityRepository().upsert_relationship_type(
            _TENANT_A,
            "sch-appears-in",
            name="appears-in",
            display_name="Appears In",
            source_types=["person"],
            target_types=["story"],
        )

        class _Validator:
            def resolve_relationship_artifact(self, tenant_id, schema_id, major=1):
                class _A:
                    compiled_schema = {"properties": {"role": {}, "year": {}}}

                return _A() if schema_id == "sch-appears-in" else None

        monkeypatch.setattr(adapter, "build_default_validator", lambda: _Validator())

    def test_declared_edge_fields_are_accepted(self, declared_edges, views_handler, lambda_context):
        response = views_handler(
            _event("POST", "/entity-views", body=self._definition(["role", "year"])), lambda_context
        )
        assert response["statusCode"] == 201, response["body"]

    def test_an_undeclared_edge_field_is_refused_with_the_entry_addressed(
        self, declared_edges, views_handler, lambda_context
    ):
        response = views_handler(
            _event("POST", "/entity-views", body=self._definition(["role", "character"])),
            lambda_context,
        )
        assert response["statusCode"] == 422, response["body"]
        errors = _body(response)["error"]["details"]["errors"]
        assert [(e["code"], e["field"]) for e in errors] == [
            ("ENTITYVIEW-028", "sections.0.relationshipProfile.edgeFields.1")
        ]

    def test_an_unresolvable_relationship_schema_skips_the_rule(
        self, tables, views_handler, lambda_context
    ):
        """No stub, no artifact — so ``edge_fields`` stays unknown and the same
        body is accepted. The never-false-flag rule, at the relationship level."""
        import infra.repositories as _repo_mod

        _repo_mod.EntityRepository().upsert_relationship_type(
            _TENANT_A,
            "sch-appears-in",
            name="appears-in",
            display_name="Appears In",
            source_types=["person"],
            target_types=["story"],
        )
        response = views_handler(
            _event("POST", "/entity-views", body=self._definition(["role", "character"])),
            lambda_context,
        )
        assert response["statusCode"] == 201, response["body"]


class TestColumnPresetsAreAcceptedAtTheStructuralStage:
    """The new layout vocabulary passes the closed schema; a value outside it still does not."""

    @pytest.mark.parametrize(
        "extra",
        [
            {"columns": "three"},
            {"columns": "wide-left"},
            {"groups": [{"id": "g", "label": "G", "columns": "wide-right"}]},
        ],
    )
    def test_a_known_preset_is_accepted(self, tables, views_handler, lambda_context, extra):
        definition = _definition(
            "person",
            arrangement="stacked",
            sections=[{"id": "sec-map", "component": "map", "placement": {"zone": "c", "span": 3}}],
        )
        definition.update(extra)
        if "groups" in extra:
            definition["sections"][0]["placement"]["group"] = "g"
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 201, response["body"]

    @pytest.mark.parametrize("columns", ["four", "", 3])
    def test_an_unknown_preset_is_refused(self, tables, views_handler, lambda_context, columns):
        definition = _definition(
            "person",
            arrangement="stacked",
            sections=[{"id": "sec-map", "component": "map", "placement": {"zone": "a"}}],
        )
        definition["columns"] = columns
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 400, response["body"]

    def test_span_four_is_refused(self, tables, views_handler, lambda_context):
        definition = _definition(
            "person",
            sections=[{"id": "sec-map", "component": "map", "placement": {"span": 4}}],
        )
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 400, response["body"]
