"""Route tests for the Entity Views API — moto-backed, full stack.

Every test drives the REAL Lambda entry (`api_middleware` → resolver → route →
repository → moto DynamoDB): request contexts come from event claims exactly
as the authorizer emits them, so the RBAC matcher, tenant isolation, and the
typed ENTITYVIEW-0xx envelopes are exercised end to end, not mocked.

Covers: structural validation with field-level errors,
unknown-type rejection, provenance partitions + occ conflicts (409 refresh
path; draft-conflict naming the author), platform-scope (SYSTEM) JWT-write
rejection, `entity-views` permission enforcement, and cross-tenant negatives.
"""

import json

import boto3
import pytest
from infra.repositories import SYSTEM_TENANT_ID
from moto import mock_aws

VIEWS_TABLE = "test-entity-views-table"
ENTITIES_TABLE = "test-entities-table"

_TENANT_A = "tenant-a"
_TENANT_B = "tenant-b"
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

        # Type-catalog projection rows (what project_schema_types maintains):
        # a SYSTEM type every tenant sees, a tenant-a type, and a deprecated one.
        repo = _entities_repo_mod.EntityRepository()
        repo.upsert_entity_type(
            SYSTEM_TENANT_ID, "sch-person", slug="person", display_name="Person", origin="system"
        )
        repo.upsert_entity_type(
            _TENANT_A, "sch-character", slug="character", display_name="Character"
        )
        repo.upsert_entity_type(
            _TENANT_A, "sch-retired", slug="retired", display_name="Retired", status="deprecated"
        )
        # Relationship-type projection rows (what the same worker maintains).
        # Required because the semantic stage resolves a bound
        # ``relationshipType`` against this catalog: a section pointing at a type
        # no partition declares is refused (ENTITYVIEW-019), which is the whole
        # point of the rule — so a fixture that binds one has to declare it.
        repo.upsert_relationship_type(
            _TENANT_A,
            "sch-appears-in",
            name="appears-in",
            display_name="Appears In",
            source_types=["person"],
            target_types=["story"],
        )

        yield ddb

        _entities_repo_mod._dynamodb_resource = None
        _views_repo_mod._dynamodb_resource = None
        _views_repo_mod._ll_client = None


def _event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    tenant_id: str = _TENANT_A,
    user_id: str = "user-1",
    permissions: str = _ALL_PERMS,
    query: dict | None = None,
) -> dict:
    claims = {"custom:tenant_id": tenant_id, "sub": user_id}
    if permissions:
        claims["custom:permissions"] = permissions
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
            {
                "id": "sec-meta",
                "component": "metadata-table",
                "placement": {"rail": True},
            }
        ],
    }
    definition.update(overrides)
    return definition


def _body(response) -> dict:
    return json.loads(response["body"])


def _create_draft(views_handler, lambda_context, **event_kwargs):
    response = views_handler(
        _event("POST", "/entity-views", body=_definition(), **event_kwargs), lambda_context
    )
    assert response["statusCode"] == 201, response["body"]
    return response


class TestCreateDraft:
    def test_create_valid_returns_201_camelcase_envelope(
        self, tables, views_handler, lambda_context
    ):
        response = views_handler(
            _event("POST", "/entity-views", body=_definition()), lambda_context
        )

        assert response["statusCode"] == 201
        body = _body(response)
        assert "meta" in body
        data = body["data"]
        assert data["entityTypeId"] == "person"
        assert data["scope"] == "tenant"
        assert data["status"] == "draft"
        assert data["revision"] == 1
        assert data["schemaVersion"] == "1"
        assert data["createdBy"] == "user-1"
        # The definition document rides verbatim (already camelCase).
        assert data["definition"] == _definition()
        # Store vocabulary never leaks onto the wire.
        assert "SYSTEM" not in response["body"]

    def test_create_invalid_component_is_001_with_field_path(
        self, tables, views_handler, lambda_context
    ):
        definition = _definition()
        definition["sections"][0]["component"] = "hero-banner"

        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)

        assert response["statusCode"] == 400
        error = _body(response)["error"]
        assert error["code"] == "ENTITYVIEW-001"
        fields = {e["field"] for e in error["details"]["errors"]}
        assert "sections.0.component" in fields

    def test_create_missing_schema_version_is_001(self, tables, views_handler, lambda_context):
        definition = _definition()
        del definition["schemaVersion"]

        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)

        assert response["statusCode"] == 400
        assert _body(response)["error"]["code"] == "ENTITYVIEW-001"

    def test_create_unknown_entity_type_is_002(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event("POST", "/entity-views", body=_definition("ghost")), lambda_context
        )

        assert response["statusCode"] == 422
        assert _body(response)["error"]["code"] == "ENTITYVIEW-002"

    def test_create_deprecated_entity_type_is_002(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event("POST", "/entity-views", body=_definition("retired")), lambda_context
        )

        assert response["statusCode"] == 422
        assert _body(response)["error"]["code"] == "ENTITYVIEW-002"

    def test_create_tenant_authored_type_is_known(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event("POST", "/entity-views", body=_definition("character")), lambda_context
        )

        assert response["statusCode"] == 201


class TestTheColdPathWhenTheProjectionHasNotCaughtUp:
    """The semantic gate asks the OWNER before it refuses.

    The ``ENTITYTYPE#`` projection is maintained over EventBridge → SQS → Lambda and
    then read eventually-consistently, so a miss has two meanings. The requests that
    miss are overwhelmingly the ones where the type was JUST created — the Schema
    Builder hand-off offering a page the instant a publish returns, and the
    import engine creating a type and its view in one run. Refusing those on
    a projection read alone is the propagation-lag rejection this closes.

    Every row here drives the real Lambda entry with the seam stubbed at
    ``infra.sigv4.signed_request``, because what matters is the STATUS THE CALLER GETS,
    not what the helper returned.
    """

    @staticmethod
    def _seam(monkeypatch, *, status_code=200, payload=None, raises=None):  # noqa: D102
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test")

        def fake(*_args, **_kwargs):
            if raises is not None:
                raise raises
            return type("R", (), {"status_code": status_code, "json": lambda self: payload or {}})()

        monkeypatch.setattr("infra.sigv4.signed_request", fake)

    @staticmethod
    def _catalog(name: str, *, active_major: int | None = 1, status: str = "active") -> dict:
        """The by-namespace block-config envelope the authority now point-reads.

        V2 resolves a type slug straight to its block, so there is no item list and no
        cursor: ``activeMajor`` alone says whether the type is a contract yet.
        """
        return {
            "data": {
                "blockId": f"blk-{name}",
                "namespace": name,
                "grain": "whole",
                "status": status,
                "versioningEnabled": True,
                "promotionPolicy": {"writeMode": "direct"},
                "aliasPolicy": None,
                "activeMajor": active_major,
                "granularity": None,
            }
        }

    def test_a_just_created_type_is_admitted_on_the_authority_of_the_catalog(
        self, tables, views_handler, lambda_context, monkeypatch
    ):
        # `ghost` is in no projection row in this fixture — it is exactly the shape of a
        # type published seconds ago.
        self._seam(monkeypatch, payload=self._catalog("ghost"))

        response = views_handler(
            _event("POST", "/entity-views", body=_definition("ghost")), lambda_context
        )

        assert response["statusCode"] == 201, response["body"]

    def test_a_type_the_catalog_denies_is_still_422(
        self, tables, views_handler, lambda_context, monkeypatch
    ):
        # The fallback must not become an admit-everything. An authoritative 404 — no block
        # claims this namespace — is a real answer.
        self._seam(monkeypatch, status_code=404, payload={})

        response = views_handler(
            _event("POST", "/entity-views", body=_definition("ghost")), lambda_context
        )

        assert response["statusCode"] == 422
        assert _body(response)["error"]["code"] == "ENTITYVIEW-002"

    def test_a_type_whose_first_version_is_still_a_draft_is_admitted(
        self, tables, views_handler, lambda_context, monkeypatch
    ):
        # A block the tenant has claimed is a real type while its first version is still a
        # draft. The Templates import engine creates a type's view before it publishes the
        # type, so refusing the draft here failed every first install of such a package on
        # a live deploy. The view's own publish gate still refuses a non-contract.
        self._seam(monkeypatch, payload=self._catalog("ghost", active_major=None))

        response = views_handler(
            _event("POST", "/entity-views", body=_definition("ghost")), lambda_context
        )

        assert response["statusCode"] == 201

    def test_a_silent_catalog_is_038_not_002(
        self, tables, views_handler, lambda_context, monkeypatch
    ):
        """ "We could not check" is not "your type does not exist".

        The second sentence sends the author to re-read their spelling; on a seam outage
        they will re-type a correct slug, get the same sentence, and conclude the
        platform lost their type. 038 names what was tried and is retryable.
        """
        self._seam(monkeypatch, raises=TimeoutError("connect timeout"))

        response = views_handler(
            _event("POST", "/entity-views", body=_definition("ghost")), lambda_context
        )

        assert response["statusCode"] == 503
        error = _body(response)["error"]
        assert error["code"] == "ENTITYVIEW-038"
        assert error["details"]["entityTypeId"] == "ghost"

    def test_a_refused_read_is_038_not_002(
        self, tables, views_handler, lambda_context, monkeypatch
    ):
        # 403 is what an ungranted signed request gets. Reading it as "no such type" is
        # how a missing IAM statement disguises itself as a content problem forever.
        # The body is a well-formed empty page so the STATUS is what has to catch it.
        self._seam(
            monkeypatch,
            status_code=403,
            payload={"data": {"items": [], "pagination": {"nextCursor": None}}},
        )

        response = views_handler(
            _event("POST", "/entity-views", body=_definition("ghost")), lambda_context
        )

        assert response["statusCode"] == 503
        assert _body(response)["error"]["code"] == "ENTITYVIEW-038"

    def test_a_known_type_never_asks_the_catalog(
        self, tables, views_handler, lambda_context, monkeypatch
    ):
        """The fallback costs nothing on the warm path.

        Every write in this service passes this gate. If the confirmation ran on the
        happy path it would put a synchronous cross-service call on every save.
        """
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test")

        def boom(*_args, **_kwargs):
            raise AssertionError("the catalog must not be asked about a projected type")

        monkeypatch.setattr("infra.sigv4.signed_request", boom)

        response = views_handler(
            _event("POST", "/entity-views", body=_definition("character")), lambda_context
        )

        assert response["statusCode"] == 201

    def test_a_deprecated_type_is_not_resurrected_by_the_fallback(
        self, tables, views_handler, lambda_context, monkeypatch
    ):
        """A deprecated type reads as unknown at this gate, and must keep doing so.

        Under V1 the catalog was asked with ``status=active`` so a deprecated definition was
        simply not in the answer. V2 point-reads the block instead, and the equivalent signal
        is ``activeMajor``: a block whose majors are all deprecated or archived has none, so
        it still reads as absent. This row exists because the obvious implementation — ask
        whether the block exists — would quietly re-admit every deprecated type the
        projection deliberately excludes.
        """
        self._seam(
            monkeypatch, payload=self._catalog("retired", active_major=None, status="deprecated")
        )

        response = views_handler(
            _event("POST", "/entity-views", body=_definition("retired")), lambda_context
        )

        assert response["statusCode"] == 422
        assert _body(response)["error"]["code"] == "ENTITYVIEW-002"

    def test_jwt_platform_scope_write_is_005(self, tables, views_handler, lambda_context):
        """JWT writes to the SYSTEM partition are typed rejections."""
        response = views_handler(
            _event("POST", "/entity-views", body=_definition(scope="platform")),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"

    def test_create_over_existing_draft_is_004_naming_author(
        self, tables, views_handler, lambda_context
    ):
        _create_draft(views_handler, lambda_context, user_id="alice")

        response = views_handler(
            _event("POST", "/entity-views", body=_definition(), user_id="bob"), lambda_context
        )

        assert response["statusCode"] == 409
        error = _body(response)["error"]
        assert error["code"] == "ENTITYVIEW-004"
        assert error["details"]["draftAuthor"] == "alice"
        assert "alice" in error["message"]

    def test_a_human_posting_an_identical_document_still_gets_the_409(
        self, tables, views_handler, lambda_context
    ):
        """The identical-document path is a SERVICE replay, and only that.

        For a person the 409 is a collaboration signal — "alice is already drafting
        this" — and an identical body does not make that conversation unnecessary. The
        row above already covers it (bob posts the same `_definition()`), so this row
        states the rule the earlier change had to preserve rather than re-asserting
        the mechanics.
        """
        _create_draft(views_handler, lambda_context, user_id="alice")
        response = views_handler(
            _event("POST", "/entity-views", body=_definition(), user_id="alice"), lambda_context
        )
        assert response["statusCode"] == 409

    def test_a_service_replaying_an_identical_document_gets_the_existing_draft(
        self, tables, views_handler, lambda_context
    ):
        """The interrupted-import replay.

        The engine created this draft and its job died before the activate step; the
        retry sends the same document. Nothing is written and nothing is overwritten,
        so 409 → "already created" is not needed at the engine and the dangerous
        reclassification that published WHATEVER draft was there is gone.
        """
        _create_draft(views_handler, lambda_context, user_id="importer")
        event = _event("POST", "/entity-views", body=_definition(), user_id="importer")
        event["requestContext"]["authorizer"]["claims"]["principalType"] = "service"

        response = views_handler(event, lambda_context)

        assert response["statusCode"] == 200
        assert _body(response)["data"]["entityTypeId"] == "person"
        # The stored draft is untouched: same author, same revision.
        assert _body(response)["data"]["revision"] == 1

    def test_a_service_sending_a_DIFFERENT_document_is_refused(
        self, tables, views_handler, lambda_context
    ):
        """The whole reason the exception is content-keyed.

        A tenant's own unfinished draft is not the engine's draft, and adopting it would
        publish their work-in-progress as the release's version N+1. Nothing on a draft
        row says who made it, so the document is the discriminator — and a different one
        fails the import cleanly instead.
        """
        _create_draft(views_handler, lambda_context, user_id="alice")
        event = _event(
            "POST",
            "/entity-views",
            body=_definition(header={"titleBinding": "nickname"}),
            user_id="importer",
        )
        event["requestContext"]["authorizer"]["claims"]["principalType"] = "service"

        response = views_handler(event, lambda_context)

        assert response["statusCode"] == 409
        assert _body(response)["error"]["code"] == "ENTITYVIEW-004"

    def test_create_requires_create_permission(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event(
                "POST",
                "/entity-views",
                body=_definition(),
                permissions="entity-views:update",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-009"

    def test_tenant_wildcard_grant_satisfies_create(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event("POST", "/entity-views", body=_definition(), permissions="*:*"),
            lambda_context,
        )

        assert response["statusCode"] == 201


class TestUpdateDraft:
    def test_occ_save_increments_revision(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context, user_id="alice")

        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1, "definition": _definition()},
                user_id="bob",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["revision"] == 2
        assert data["updatedBy"] == "bob"
        assert data["createdBy"] == "alice"  # creation provenance survives saves

    def test_stale_revision_is_003_with_refresh_path(self, tables, views_handler, lambda_context):
        """Conflicting saves are rejected with a refresh path, never merged."""
        _create_draft(views_handler, lambda_context)
        first = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1, "definition": _definition()},
                user_id="winner",
            ),
            lambda_context,
        )
        assert first["statusCode"] == 200

        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1, "definition": _definition()},
                user_id="loser",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 409
        error = _body(response)["error"]
        assert error["code"] == "ENTITYVIEW-003"
        assert error["details"]["currentRevision"] == 2
        assert error["details"]["updatedBy"] == "winner"

    def test_update_missing_draft_is_006(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1, "definition": _definition()},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"

    def test_path_body_entity_type_mismatch_is_001(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(
            _event(
                "PUT",
                "/entity-views/character/draft",
                body={"revision": 1, "definition": _definition("person")},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 400
        error = _body(response)["error"]
        assert error["code"] == "ENTITYVIEW-001"
        assert error["details"]["errors"][0]["field"] == "entityTypeId"

    def test_update_platform_scope_is_005(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1, "definition": _definition(scope="platform")},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"

    def test_update_requires_update_permission(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1, "definition": _definition()},
                permissions="entity-views:create",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403

    def test_update_requires_revision(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(
            _event("PUT", "/entity-views/person/draft", body={"definition": _definition()}),
            lambda_context,
        )

        assert response["statusCode"] == 400


class TestDeleteDraft:
    def test_delete_then_get_is_gone(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(_event("DELETE", "/entity-views/person/draft"), lambda_context)
        assert response["statusCode"] == 204

        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert response["statusCode"] == 404

    def test_delete_missing_is_006(self, tables, views_handler, lambda_context):
        response = views_handler(_event("DELETE", "/entity-views/person/draft"), lambda_context)

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"

    def test_delete_with_delete_only_grant_succeeds(self, tables, views_handler, lambda_context):
        """Discard gates on the dedicated ``entity-views:delete``."""
        _create_draft(views_handler, lambda_context)

        response = views_handler(
            _event("DELETE", "/entity-views/person/draft", permissions="entity-views:delete"),
            lambda_context,
        )

        assert response["statusCode"] == 204

    def test_delete_with_update_only_grant_is_403(self, tables, views_handler, lambda_context):
        """An editor who can save drafts cannot discard them without :delete."""
        _create_draft(views_handler, lambda_context)

        response = views_handler(
            _event("DELETE", "/entity-views/person/draft", permissions="entity-views:update"),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-009"
        # The draft survives the refused delete.
        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert response["statusCode"] == 200


class TestGetView:
    def test_get_returns_draft_and_no_active(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["entityTypeId"] == "person"
        assert data["draft"]["revision"] == 1
        assert data["draft"]["definition"] == _definition()
        assert data.get("active") is None

    def test_get_absent_view_is_006(self, tables, views_handler, lambda_context):
        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"

    def test_read_accepts_any_entity_views_action(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)

        response = views_handler(
            _event("GET", "/entity-views/person", permissions="entity-views:publish"),
            lambda_context,
        )

        assert response["statusCode"] == 200

    def test_read_without_subject_is_403(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event("GET", "/entity-views/person", permissions="entities:read"),
            lambda_context,
        )

        assert response["statusCode"] == 403


class TestGetViewCarriesTheDriftFlags:
    """The drift plane's row, reachable.

    On the per-type detail read only. Joining it onto the LIST would be a point-read per
    item on a paginated query, and shaping "one row per entity type with a flag column" is
    the management surface's own read problem, which wants a projection rather
    than a fan-out of gets.
    """

    def _flags_row(self, **overrides):
        from domain.view_drift import build_flags_row

        base = {
            "entity_type_id": "person",
            "scope": "tenant",
            "flags": [],
            "findings": [],
            "field_set_resolved": True,
            "checked_version": 2,
            "trigger": "SchemaVersionPublished",
            "checked_by": "event:e1",
            "now": "2026-08-14T00:00:00Z",
        }
        return build_flags_row(**{**base, **overrides})

    @staticmethod
    def _put(row):
        from infra.views_repository import ViewsRepository

        ViewsRepository().put_flags(_TENANT_A, row)

    def _flags(self, views_handler, lambda_context):
        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert response["statusCode"] == 200, response["body"]
        return _body(response)["data"].get("flags")

    def test_a_never_checked_view_carries_NO_flags_object(
        self, tables, views_handler, lambda_context
    ):
        """Absent, not empty. "Never checked" and "checked, clean" are different facts, and
        a surface that conflates them reports health it has not earned."""
        _create_draft(views_handler, lambda_context)
        assert self._flags(views_handler, lambda_context) is None

    def test_a_clean_check_carries_an_EMPTY_list_and_a_timestamp(
        self, tables, views_handler, lambda_context
    ):
        _create_draft(views_handler, lambda_context)
        self._put(self._flags_row())

        flags = self._flags(views_handler, lambda_context)
        assert flags["flags"] == []
        assert flags["needsAttention"] is False
        assert flags["checkedAt"] == "2026-08-14T00:00:00Z"
        assert flags["checkedVersion"] == 2

    def test_a_flagged_view_carries_its_conclusions_AND_its_specifics(
        self, tables, views_handler, lambda_context
    ):
        from domain.view_drift import SEVERITY_ATTENTION, ViewFlag
        from domain.view_semantics import SemanticFinding

        _create_draft(views_handler, lambda_context)
        self._put(
            self._flags_row(
                flags=[
                    ViewFlag(
                        kind="stale-bindings",
                        severity=SEVERITY_ATTENTION,
                        message="two bindings no longer resolve",
                        count=2,
                    )
                ],
                findings=[
                    SemanticFinding(
                        code="ENTITYVIEW-021",
                        field="sections.0.bindings.fields.0",
                        rule="field-exists",
                        message="gone",
                    )
                ],
            )
        )

        flags = self._flags(views_handler, lambda_context)
        assert [f["kind"] for f in flags["flags"]] == ["stale-bindings"]
        assert flags["flags"][0]["count"] == 2
        assert flags["needsAttention"] is True
        # The drift chip's "with specific stale bindings" — the detail rides under the chip.
        assert [f["code"] for f in flags["findings"]] == ["ENTITYVIEW-021"]

    def test_fieldSetResolved_rides_so_clean_is_never_confused_with_unchecked(
        self, tables, views_handler, lambda_context
    ):
        _create_draft(views_handler, lambda_context)
        self._put(self._flags_row(field_set_resolved=False))
        assert self._flags(views_handler, lambda_context)["fieldSetResolved"] is False

    def test_the_LIST_still_does_not_show_a_flag_row_as_a_view(
        self, tables, views_handler, lambda_context
    ):
        """A FLAGS row leaking into the list would appear as a view with no definition and
        no status. The repository's ``row_kind`` filter is server-side, so nothing
        downstream would catch it."""
        _create_draft(views_handler, lambda_context)
        self._put(self._flags_row())

        response = views_handler(_event("GET", "/entity-views"), lambda_context)
        items = _body(response)["data"]["items"]
        assert [item["entityTypeId"] for item in items] == ["person"]
        assert all("flags" not in item for item in items)


class TestListViews:
    def test_list_returns_paginated_camelcase_items(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context)
        response = views_handler(
            _event("POST", "/entity-views", body=_definition("character")), lambda_context
        )
        assert response["statusCode"] == 201

        response = views_handler(_event("GET", "/entity-views"), lambda_context)

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert {item["entityTypeId"] for item in data["items"]} == {"person", "character"}
        assert all(item["status"] == "draft" for item in data["items"])
        assert all("definition" not in item for item in data["items"])  # summaries
        assert data["pagination"]["hasMore"] is False

    def test_list_requires_the_subject(self, tables, views_handler, lambda_context):
        response = views_handler(_event("GET", "/entity-views", permissions=""), lambda_context)

        assert response["statusCode"] == 403


class TestTenantIsolation:
    """pre-push negatives: caller A's rows are unreachable from tenant B."""

    def test_cross_tenant_read_is_404(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context, tenant_id=_TENANT_A)

        response = views_handler(
            _event("GET", "/entity-views/person", tenant_id=_TENANT_B), lambda_context
        )

        assert response["statusCode"] == 404

    def test_cross_tenant_list_is_empty(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context, tenant_id=_TENANT_A)

        response = views_handler(
            _event("GET", "/entity-views", tenant_id=_TENANT_B), lambda_context
        )

        assert response["statusCode"] == 200
        assert _body(response)["data"]["items"] == []

    def test_cross_tenant_update_is_404_not_a_write(self, tables, views_handler, lambda_context):
        _create_draft(views_handler, lambda_context, tenant_id=_TENANT_A, user_id="alice")

        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1, "definition": _definition()},
                tenant_id=_TENANT_B,
                user_id="mallory",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 404
        # Tenant A's draft is untouched.
        response = views_handler(
            _event("GET", "/entity-views/person", tenant_id=_TENANT_A), lambda_context
        )
        assert _body(response)["data"]["draft"]["updatedBy"] == "alice"

    def test_cross_tenant_delete_is_404_and_preserves_row(
        self, tables, views_handler, lambda_context
    ):
        _create_draft(views_handler, lambda_context, tenant_id=_TENANT_A)

        response = views_handler(
            _event("DELETE", "/entity-views/person/draft", tenant_id=_TENANT_B),
            lambda_context,
        )

        assert response["statusCode"] == 404
        response = views_handler(
            _event("GET", "/entity-views/person", tenant_id=_TENANT_A), lambda_context
        )
        assert response["statusCode"] == 200


class TestSystemTenantWriteGuard:
    """A caller whose tenant id IS the SYSTEM partition id cannot write it.

    ``scope=tenant`` + ``tenant_id=SYSTEM`` resolves into the service-write-only
    ``TENANT#SYSTEM`` partition through the tenant path — the same surface the
    platform-scope rejection fences, reached sideways. Non-service principals
    get the identical typed rejection (ENTITYVIEW-005).
    """

    def test_tenant_scope_write_as_system_tenant_is_005(
        self, tables, views_handler, lambda_context
    ):
        response = views_handler(
            _event("POST", "/entity-views", body=_definition(), tenant_id=SYSTEM_TENANT_ID),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-005"


def _numeric_definition() -> dict:
    """A valid definition exercising every numeric shape the schema allows.

    Integer fields (``span``, ``pageSize``, ``previewSize``, ``defaultDepth``,
    ``allowedDepths``) plus a fractional saved-filter predicate value — the
    exact shapes DynamoDB hands back as ``Decimal`` and Pydantic v2 would leak
    as JSON *strings* without the repository's read-side conversion.
    """
    return {
        "schemaVersion": "1",
        "entityTypeId": "person",
        "scope": "tenant",
        "header": {"titleBinding": "name"},
        "groups": [{"id": "g1", "label": "Details"}],
        # A launch point is required whenever the graph is enabled (rule
        # ENTITYVIEW-015): an enabled graph nothing can open is an authoring
        # error, and the semantic validator caught this fixture authoring one.
        "graph": {
            "enabled": True,
            "defaultDepth": 2,
            "allowedDepths": [1, 2],
            "launchPoints": {"headerAction": True},
        },
        "sections": [
            {
                "id": "sec-relationships",
                "component": "relationship-table",
                "placement": {"group": "g1", "zone": "a", "span": 2},
                "relationshipProfile": {
                    "relationshipType": "appears-in",
                    "pageSize": 25,
                    "previewSize": 5,
                },
            },
            {
                "id": "sec-assets",
                "component": "asset-table",
                "placement": {"group": "g1", "zone": "b", "span": 1},
                "savedFilters": [
                    {"label": "High score", "predicate": {"field": "score", "value": 0.75}}
                ],
            },
        ],
    }


class TestNumericRoundTrip:
    """Stored numbers come back as JSON numbers, never strings (read-path fix).

    The regression: definitions stored via float→Decimal came back with every
    number serialized as a JSON string (Pydantic v2 ``Any``-typed nested
    Decimals), so a GET→PUT of an *unchanged* definition failed the jsonschema
    integer checks with a 400.
    """

    def test_get_returns_json_numbers_and_put_back_round_trips(
        self, tables, views_handler, lambda_context
    ):
        definition = _numeric_definition()
        response = views_handler(_event("POST", "/entity-views", body=definition), lambda_context)
        assert response["statusCode"] == 201, response["body"]

        # GET: every numeric field is a JSON number of the right kind.
        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert response["statusCode"] == 200
        draft = _body(response)["data"]["draft"]
        fetched = draft["definition"]

        rel = fetched["sections"][0]["relationshipProfile"]
        assert type(rel["pageSize"]) is int
        assert type(rel["previewSize"]) is int
        assert type(fetched["sections"][0]["placement"]["span"]) is int
        assert type(fetched["graph"]["defaultDepth"]) is int
        assert all(type(d) is int for d in fetched["graph"]["allowedDepths"])
        predicate_value = fetched["sections"][1]["savedFilters"][0]["predicate"]["value"]
        assert type(predicate_value) is float
        assert predicate_value == 0.75
        assert fetched == definition

        # PUT the fetched body back unchanged: the occ save must pass the
        # structural gate (no "'25' is not of type integer" 400s).
        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": draft["revision"], "definition": fetched},
            ),
            lambda_context,
        )
        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"]["revision"] == 2


class TestHealthRoute:
    """GET /entity-views/health is the domain self-test, not a type read.

    Pins registration order: the literal health path is declared ahead of the
    dynamic ``/entity-views/<entity_type_id>`` matcher, so it must return the
    health payload — never ENTITYVIEW-006 for an "entity type" named health.
    """

    def test_health_returns_payload_not_006(self, tables, views_handler, lambda_context):
        response = views_handler(_event("GET", "/entity-views/health"), lambda_context)

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["domain"] == "entity-views"
        assert {check["id"] for check in data["checks"]} == {
            "entity-views-table",
            "entities-data-table",
            "entities-control-table",
        }
        assert "ENTITYVIEW-006" not in response["body"]


class TestSystemPartitionReadIsolation:
    """SYSTEM-partition rows are invisible to tenant management reads.

    Seeds a SYSTEM draft + active row directly (as the seed installer
    will) and pins the structural isolation: the tenant list never surfaces
    them, the tenant GET 404s, and a tenant DELETE 404s without touching the
    seeded row.
    """

    @staticmethod
    def _seed_system_rows() -> None:
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(VIEWS_TABLE)
        common = {
            "PK": f"TENANT#{SYSTEM_TENANT_ID}",
            "tenant_id": SYSTEM_TENANT_ID,
            "entity_type_id": "person",
            "scope": "platform",
            "schema_version": "1",
            "created_at": "2026-08-09T00:00:00Z",
            "created_by": "system-installer",
            "updated_at": "2026-08-09T00:00:00Z",
            "updated_by": "system-installer",
        }
        table.put_item(
            Item={
                **common,
                "SK": "VIEW#person#DRAFT",
                "row_kind": "DRAFT",
                "revision": 1,
                "definition": {"schemaVersion": "1", "entityTypeId": "person"},
            }
        )
        table.put_item(
            Item={
                **common,
                "SK": "VIEW#person#ACTIVE",
                "row_kind": "ACTIVE",
                "version": 1,
                "definition": {"schemaVersion": "1", "entityTypeId": "person"},
            }
        )

    def test_tenant_list_omits_system_rows(self, tables, views_handler, lambda_context):
        self._seed_system_rows()

        response = views_handler(_event("GET", "/entity-views"), lambda_context)

        assert response["statusCode"] == 200
        assert _body(response)["data"]["items"] == []

    def test_tenant_get_of_system_only_type_is_404(self, tables, views_handler, lambda_context):
        self._seed_system_rows()

        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"

    def test_tenant_delete_is_404_and_preserves_system_row(
        self, tables, views_handler, lambda_context
    ):
        self._seed_system_rows()

        response = views_handler(_event("DELETE", "/entity-views/person/draft"), lambda_context)

        assert response["statusCode"] == 404
        assert _body(response)["error"]["code"] == "ENTITYVIEW-006"
        # The seeded SYSTEM draft row survives, byte for byte where it matters.
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(VIEWS_TABLE)
        item = table.get_item(
            Key={"PK": f"TENANT#{SYSTEM_TENANT_ID}", "SK": "VIEW#person#DRAFT"}
        ).get("Item")
        assert item is not None
        assert item["updated_by"] == "system-installer"
