"""Route tests for the view resolution endpoint — moto-backed, full stack.

Every test drives the REAL Lambda entry (`api_middleware` → resolver → route →
repository → moto DynamoDB). Covers: the resolution ladder
(tenant ACTIVE → SYSTEM ACTIVE → Generic-Fallback sentinel, never a 404 on
view absence), the ≤2 point-read budget pinned by a repository call-count
spy, ETag + ``Cache-Control: no-cache`` on 200 AND 304 with a lenient
``If-None-Match`` parse, ETag movement across publish/archive/rollback,
archive-then-re-resolve, tenant isolation in both directions, the
``entities:read`` permission crossover (consumers are entity readers, not
view managers), the route-collision pin (the literal ``/resolve`` path must
never be swallowed by ``GET /entity-views/<entity_type_id>``), and the rung
telemetry.

Lifecycle setup (publish/archive/rollback) rides the real lifecycle routes;
their ``publish_event`` is stubbed out module-wide (the established pattern —
resolution itself emits nothing).

"""

import json
from unittest.mock import MagicMock

import boto3
import pytest
from aws_lambda_powertools.metrics import MetricUnit
from infra.repositories import SYSTEM_TENANT_ID
from moto import mock_aws

VIEWS_TABLE = "test-entity-views-table"
ENTITIES_TABLE = "test-entities-table"

_TENANT_A = "tenant-a"
_TENANT_B = "tenant-b"
#: Manager grants — everything the entity-views subject offers, which
#: deliberately does NOT include the resolve permission (entities:read).
_MANAGER_PERMS = "entity-views:create,entity-views:update,entity-views:delete,entity-views:publish"
#: What a page-opening consumer holds (rbac.PERM_RESOLVE).
_READER_PERMS = "entities:read"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entity-views")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entity-views")
    monkeypatch.setenv("ENTITY_VIEWS_TABLE_NAME", VIEWS_TABLE)
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", ENTITIES_TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", ENTITIES_TABLE)


@pytest.fixture(autouse=True)
def _silence_lifecycle_events(views_modules, monkeypatch):
    """Stub the lifecycle routes' publish_event — setup plumbing, not the SUT."""
    for module_name in ("publish_view", "archive_view", "rollback_view"):
        monkeypatch.setattr(views_modules[module_name], "publish_event", lambda *_a, **_k: "evt")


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


def _event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    tenant_id: str = _TENANT_A,
    user_id: str = "user-1",
    permissions: str = _MANAGER_PERMS,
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
            {"id": "sec-meta", "component": "metadata-table", "placement": {"rail": True}}
        ],
    }
    definition.update(overrides)
    return definition


def _body(response) -> dict:
    return json.loads(response["body"])


def _headers(response) -> dict:
    """Flatten Powertools' multiValueHeaders + plain headers into one dict."""
    headers = dict(response.get("headers") or {})
    for key, values in (response.get("multiValueHeaders") or {}).items():
        if key not in headers and values:
            headers[key] = values[0] if isinstance(values, list) else values
    return headers


def _create_draft(views_handler, lambda_context, entity_type_id="person", **event_kwargs):
    response = views_handler(
        _event("POST", "/entity-views", body=_definition(entity_type_id), **event_kwargs),
        lambda_context,
    )
    assert response["statusCode"] == 201, response["body"]
    return response


def _publish(views_handler, lambda_context, entity_type_id="person", **event_kwargs):
    response = views_handler(
        _event("POST", f"/entity-views/{entity_type_id}/publish", **event_kwargs),
        lambda_context,
    )
    assert response["statusCode"] == 200, response["body"]
    return response


def _publish_view(views_handler, lambda_context, definition=None, **event_kwargs):
    """Create-and-publish in one step; returns the publish response."""
    definition = definition or _definition()
    response = views_handler(
        _event("POST", "/entity-views", body=definition, **event_kwargs), lambda_context
    )
    assert response["statusCode"] == 201, response["body"]
    return _publish(views_handler, lambda_context, definition["entityTypeId"], **event_kwargs)


def _resolve(
    views_handler,
    lambda_context,
    entity_type_id="person",
    *,
    tenant_id: str = _TENANT_A,
    permissions: str = _READER_PERMS,
    if_none_match: str | None = None,
    query: dict | None = None,
):
    """Drive GET /entity-views/resolve; ``query`` overrides the param dict."""
    if query is None:
        query = {"entityType": entity_type_id} if entity_type_id is not None else {}
    event = _event(
        "GET",
        "/entity-views/resolve",
        tenant_id=tenant_id,
        permissions=permissions,
        query=query,
    )
    if if_none_match is not None:
        event["headers"]["If-None-Match"] = if_none_match
    return views_handler(event, lambda_context)


def _seed_row(tenant_id: str, sk: str, **attrs) -> None:
    boto3.resource("dynamodb", region_name="us-east-1").Table(VIEWS_TABLE).put_item(
        Item={"PK": f"TENANT#{tenant_id}", "SK": sk, **attrs}
    )


def _seed_system_active(version: int = 3, definition: dict | None = None) -> dict:
    """Seed the SYSTEM partition's ACTIVE row (what the 1.16 installer writes)."""
    definition = definition or _definition(header={"titleBinding": "systemTitle"})
    _seed_row(
        SYSTEM_TENANT_ID,
        "VIEW#person#ACTIVE",
        row_kind="ACTIVE",
        entity_type_id="person",
        scope="platform",
        version=version,
        definition=definition,
    )
    return definition


class TestResolveLadder:
    """Tenant ACTIVE → SYSTEM ACTIVE → fallback sentinel, never a 404."""

    def test_tenant_rung_serves_the_published_body(self, tables, views_handler, lambda_context):
        _publish_view(views_handler, lambda_context)

        response = _resolve(views_handler, lambda_context)

        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data["entityType"] == "person"
        assert data["rung"] == "tenant"
        assert data["scope"] == "tenant"
        assert data["version"] == 1
        # The published definition rides VERBATIM off the ACTIVE snapshot.
        assert data["body"] == _definition()
        assert "meta" in _body(response)  # envelope on 200

    def test_platform_rung_serves_the_system_seed(self, tables, views_handler, lambda_context):
        seeded = _seed_system_active(version=3)

        response = _resolve(views_handler, lambda_context)

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["rung"] == "platform"
        assert data["scope"] == "platform"
        assert data["version"] == 3
        assert data["body"] == seeded

    def test_tenant_rung_beats_the_platform_seed(self, tables, views_handler, lambda_context):
        """The ladder stops at the first hit — a tenant view shadows SYSTEM."""
        _seed_system_active()
        tenant_definition = _definition(header={"titleBinding": "tenantTitle"})
        _publish_view(views_handler, lambda_context, definition=tenant_definition)

        response = _resolve(views_handler, lambda_context)

        data = _body(response)["data"]
        assert data["rung"] == "tenant"
        assert data["body"] == tenant_definition
        assert data["body"]["header"]["titleBinding"] == "tenantTitle"

    def test_nothing_published_is_the_fallback_sentinel_not_404(
        self, tables, views_handler, lambda_context
    ):
        """Resolution NEVER 404s on view absence: 200 + explicit nulls."""
        response = _resolve(views_handler, lambda_context)

        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data == {
            "entityType": "person",
            "scope": None,
            "version": None,
            "rung": "fallback",
            "body": None,
        }

    def test_bogus_entity_type_walks_to_fallback(self, tables, views_handler, lambda_context):
        """Unknown types deliberately skip the catalog — no 404, no 422."""
        response = _resolve(views_handler, lambda_context, "no-such-type-anywhere")

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["rung"] == "fallback"
        assert data["entityType"] == "no-such-type-anywhere"

    def test_drafts_never_resolve(self, tables, views_handler, lambda_context):
        """An unpublished draft is invisible to resolution (fallback)."""
        _create_draft(views_handler, lambda_context)

        response = _resolve(views_handler, lambda_context)

        assert _body(response)["data"]["rung"] == "fallback"

    def test_resolve_serves_the_snapshot_not_the_draft(self, tables, views_handler, lambda_context):
        """Post-publish draft edits never leak into resolution."""
        published = _definition(header={"titleBinding": "published"})
        _publish_view(views_handler, lambda_context, definition=published)
        draft = _definition(header={"titleBinding": "draftEdit"})
        response = views_handler(_event("POST", "/entity-views", body=draft), lambda_context)
        assert response["statusCode"] == 201

        response = _resolve(views_handler, lambda_context)

        assert _body(response)["data"]["body"] == published

    def test_missing_entity_type_param_is_typed_400(self, tables, views_handler, lambda_context):
        response = _resolve(views_handler, lambda_context, entity_type_id=None)

        assert response["statusCode"] == 400
        error = _body(response)["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert "entityType" in error["message"]

    def test_empty_entity_type_param_is_typed_400(self, tables, views_handler, lambda_context):
        response = _resolve(views_handler, lambda_context, query={"entityType": "  "})

        assert response["statusCode"] == 400
        assert _body(response)["error"]["code"] == "VALIDATION_ERROR"

    @pytest.mark.parametrize(
        "bad_id",
        ["ty#pe", 'per"son', "person\r\nSet-Cookie: x=1"],
        ids=["hash", "quote", "crlf"],
    )
    def test_forbidden_entity_type_charset_is_typed_400_not_fallback(
        self, tables, views_handler, lambda_context, bad_id
    ):
        """Charset gate: bytes outside ``[A-Za-z0-9._-]`` are a typed 400,
        never a 200-fallback — they would otherwise ride into the ETag
        response header (CRLF/quote chars make API Gateway reject the
        response: header self-DoS)."""
        response = _resolve(views_handler, lambda_context, bad_id)

        assert response["statusCode"] == 400
        error = _body(response)["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert "entityType" in error["message"]

    def test_version_less_seeded_active_resolves_without_500(
        self, tables, views_handler, lambda_context
    ):
        """A hand-seeded ACTIVE without a numeric version
        still resolves (version null on the wire, 0 in the ETag slot)."""
        _seed_row(
            _TENANT_A,
            "VIEW#person#ACTIVE",
            row_kind="ACTIVE",
            entity_type_id="person",
            scope="tenant",
            definition=_definition(),
        )

        response = _resolve(views_handler, lambda_context)

        assert response["statusCode"] == 200, response["body"]
        data = _body(response)["data"]
        assert data["rung"] == "tenant"
        assert data["version"] is None
        assert _headers(response)["ETag"] == '"tenant:tenant-a:person:0"'


class TestRouteCollision:
    """The literal /entity-views/resolve must never be swallowed by get_view."""

    def test_resolve_path_hits_the_resolver_not_get_view(
        self, tables, views_handler, lambda_context
    ):
        """A caller holding ONLY entities:read gets the resolver: get_view
        would 403 this grant (it wants an entity-views subject) and, for an
        "entity type" literally named resolve, would 404 ENTITYVIEW-006 —
        neither may ever happen."""
        response = _resolve(views_handler, lambda_context, permissions=_READER_PERMS)

        assert response["statusCode"] == 200, response["body"]
        assert _body(response)["data"]["rung"] == "fallback"
        assert "ENTITYVIEW-006" not in response["body"]

    def test_resolve_shape_even_with_manager_grants(self, tables, views_handler, lambda_context):
        """With BOTH subjects granted the path still routes to the resolver —
        the response is the resolution shape, never the management detail."""
        response = _resolve(
            views_handler,
            lambda_context,
            permissions=_MANAGER_PERMS + "," + _READER_PERMS,
        )

        assert response["statusCode"] == 200
        data = _body(response)["data"]
        assert data["rung"] == "fallback"
        assert "draft" not in data  # ViewDetailResponse's signature key

    def test_dynamic_get_view_still_matches_real_ids(self, tables, views_handler, lambda_context):
        """Registration reorder regression: get_view keeps serving real ids."""
        _create_draft(views_handler, lambda_context)

        response = views_handler(_event("GET", "/entity-views/person"), lambda_context)

        assert response["statusCode"] == 200
        assert _body(response)["data"]["draft"]["revision"] == 1


class TestResolvePermissions:
    """The deliberate subject crossover: consumers are entity READERS."""

    def test_entities_read_alone_resolves(self, tables, views_handler, lambda_context):
        response = _resolve(views_handler, lambda_context, permissions="entities:read")

        assert response["statusCode"] == 200

    def test_view_manager_grants_alone_are_403(self, tables, views_handler, lambda_context):
        """Every entity-views management action together still cannot resolve
        — the crossover is real, not a superset."""
        response = _resolve(views_handler, lambda_context, permissions=_MANAGER_PERMS)

        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-009"

    def test_no_permissions_is_403(self, tables, views_handler, lambda_context):
        response = _resolve(views_handler, lambda_context, permissions="")

        assert response["statusCode"] == 403

    def test_tenant_wildcard_grant_resolves(self, tables, views_handler, lambda_context):
        response = _resolve(views_handler, lambda_context, permissions="*:*")

        assert response["statusCode"] == 200


class TestResolveCaching:
    """ETag = (scope, entityType, version); no-cache; 304 steady state."""

    def test_200_carries_etag_and_no_cache(self, tables, views_handler, lambda_context):
        _publish_view(views_handler, lambda_context)

        response = _resolve(views_handler, lambda_context)

        headers = _headers(response)
        assert headers["ETag"] == '"tenant:tenant-a:person:1"'
        assert headers["Cache-Control"] == "no-cache"

    def test_matching_if_none_match_is_304_empty_body_no_envelope(
        self, tables, views_handler, lambda_context
    ):
        _publish_view(views_handler, lambda_context)
        first = _resolve(views_handler, lambda_context)
        etag = _headers(first)["ETag"]

        response = _resolve(views_handler, lambda_context, if_none_match=etag)

        assert response["statusCode"] == 304
        assert not response.get("body")  # empty body, no JSON envelope
        headers = _headers(response)
        assert headers["ETag"] == etag  # same tag rides the 304
        assert headers["Cache-Control"] == "no-cache"  # no-cache on 304 too

    def test_fallback_rung_revalidates_to_304(self, tables, views_handler, lambda_context):
        """The constant fallback tag makes 304s work for absent views too."""
        first = _resolve(views_handler, lambda_context)
        etag = _headers(first)["ETag"]
        assert etag == '"fallback:person:0"'

        response = _resolve(views_handler, lambda_context, if_none_match=etag)

        assert response["statusCode"] == 304

    def test_if_none_match_star_is_304_on_tenant_rung(self, tables, views_handler, lambda_context):
        """RFC 7232 a bare ``*`` matches ANY current representation."""
        _publish_view(views_handler, lambda_context)

        response = _resolve(views_handler, lambda_context, if_none_match="*")

        assert response["statusCode"] == 304

    def test_if_none_match_star_is_304_on_fallback(self, tables, views_handler, lambda_context):
        """Even an absent view HAS a current representation (the sentinel),
        so ``*`` revalidates on the fallback rung too."""
        response = _resolve(views_handler, lambda_context, if_none_match="*")

        assert response["statusCode"] == 304

    @pytest.mark.parametrize(
        "header_value",
        [
            'W/"tenant:tenant-a:person:1"',  # weak prefix stripped
            "tenant:tenant-a:person:1",  # unquoted (older clients)
            '"stale:other:9", "tenant:tenant-a:person:1"',  # comma list, match anywhere
            ' W/ "tenant:tenant-a:person:1" ',  # whitespace soup
        ],
        ids=["weak", "unquoted", "comma-list", "whitespace"],
    )
    def test_if_none_match_parse_is_lenient(
        self, tables, views_handler, lambda_context, header_value
    ):
        _publish_view(views_handler, lambda_context)

        response = _resolve(views_handler, lambda_context, if_none_match=header_value)

        assert response["statusCode"] == 304

    def test_non_matching_if_none_match_is_200_with_body(
        self, tables, views_handler, lambda_context
    ):
        _publish_view(views_handler, lambda_context)

        response = _resolve(
            views_handler, lambda_context, if_none_match='"tenant:tenant-a:person:9"'
        )

        assert response["statusCode"] == 200
        assert _body(response)["data"]["body"] == _definition()

    def test_etag_changes_on_publish_archive_rollback(self, tables, views_handler, lambda_context):
        """Every lifecycle transition moves the ETag, so a client
        holding yesterday's tag always revalidates into fresh bytes."""
        # v1 published.
        _publish_view(views_handler, lambda_context)
        etag_v1 = _headers(_resolve(views_handler, lambda_context))["ETag"]
        assert etag_v1 == '"tenant:tenant-a:person:1"'

        # Publish v2 — the v1 tag must stop matching (200, new tag).
        _create_draft(views_handler, lambda_context)
        _publish(views_handler, lambda_context)
        response = _resolve(views_handler, lambda_context, if_none_match=etag_v1)
        assert response["statusCode"] == 200
        etag_v2 = _headers(response)["ETag"]
        assert etag_v2 == '"tenant:tenant-a:person:2"'
        assert etag_v2 != etag_v1

        # Rollback to v1 — the tag moves again (back to the v1 tag: same
        # scope/type/version triple = same bytes, which is exactly right).
        rollback = views_handler(
            _event("POST", "/entity-views/person/rollback", body={"version": 1}),
            lambda_context,
        )
        assert rollback["statusCode"] == 200
        response = _resolve(views_handler, lambda_context, if_none_match=etag_v2)
        assert response["statusCode"] == 200
        etag_rolled_back = _headers(response)["ETag"]
        assert etag_rolled_back == etag_v1

        # Archive — no SYSTEM seed, so the type falls to the fallback tag.
        archive = views_handler(_event("POST", "/entity-views/person/archive"), lambda_context)
        assert archive["statusCode"] == 200
        response = _resolve(views_handler, lambda_context, if_none_match=etag_rolled_back)
        assert response["statusCode"] == 200
        assert _headers(response)["ETag"] == '"fallback:person:0"'


class TestArchiveReResolve:
    """Archiving a tenant view re-resolves on next navigation."""

    def test_archive_re_resolves_to_platform_when_system_seeded(
        self, tables, views_handler, lambda_context
    ):
        system_definition = _seed_system_active(version=5)
        _publish_view(views_handler, lambda_context)
        before = _resolve(views_handler, lambda_context)
        assert _body(before)["data"]["rung"] == "tenant"
        etag_before = _headers(before)["ETag"]

        archive = views_handler(_event("POST", "/entity-views/person/archive"), lambda_context)
        assert archive["statusCode"] == 200

        after = _resolve(views_handler, lambda_context)
        data = _body(after)["data"]
        assert data["rung"] == "platform"
        assert data["version"] == 5
        assert data["body"] == system_definition
        assert _headers(after)["ETag"] == '"platform:person:5"'
        assert _headers(after)["ETag"] != etag_before

    def test_archive_re_resolves_to_fallback_when_no_seed(
        self, tables, views_handler, lambda_context
    ):
        _publish_view(views_handler, lambda_context)

        archive = views_handler(_event("POST", "/entity-views/person/archive"), lambda_context)
        assert archive["statusCode"] == 200

        after = _resolve(views_handler, lambda_context)
        data = _body(after)["data"]
        assert data["rung"] == "fallback"
        assert data["body"] is None


class TestResolveTenantIsolation:
    """Resolution is tenant-isolated end to end — both directions."""

    def test_each_tenant_resolves_only_its_own_body(self, tables, views_handler, lambda_context):
        definition_a = _definition(header={"titleBinding": "tenantABinding"})
        definition_b = _definition(header={"titleBinding": "tenantBBinding"})
        _publish_view(views_handler, lambda_context, definition=definition_a, tenant_id=_TENANT_A)
        # tenant-b needs its own catalog row? person is a SYSTEM type — visible
        # to every tenant, so B can author its own view for it.
        _publish_view(views_handler, lambda_context, definition=definition_b, tenant_id=_TENANT_B)

        response_a = _resolve(views_handler, lambda_context, tenant_id=_TENANT_A)
        response_b = _resolve(views_handler, lambda_context, tenant_id=_TENANT_B)

        body_a = _body(response_a)["data"]["body"]
        body_b = _body(response_b)["data"]["body"]
        assert body_a == definition_a
        assert body_b == definition_b
        assert body_a != body_b  # neither direction leaks

    def test_other_tenants_view_is_unreachable(self, tables, views_handler, lambda_context):
        """A tenant with no view of its own falls THROUGH the ladder — it
        never lands on another tenant's ACTIVE row."""
        _publish_view(views_handler, lambda_context, tenant_id=_TENANT_A)

        response = _resolve(views_handler, lambda_context, tenant_id=_TENANT_B)

        data = _body(response)["data"]
        assert data["rung"] == "fallback"
        assert data["body"] is None

    def test_tenant_etags_differ_for_the_same_type_and_version(
        self, tables, views_handler, lambda_context
    ):
        """The tenant-rung tag embeds the caller's partition id, so two
        tenants at the same entityType+version never share an ETag."""
        _publish_view(views_handler, lambda_context, tenant_id=_TENANT_A)
        _publish_view(views_handler, lambda_context, tenant_id=_TENANT_B)

        etag_a = _headers(_resolve(views_handler, lambda_context, tenant_id=_TENANT_A))["ETag"]
        etag_b = _headers(_resolve(views_handler, lambda_context, tenant_id=_TENANT_B))["ETag"]

        assert etag_a == f'"tenant:{_TENANT_A}:person:1"'
        assert etag_b == f'"tenant:{_TENANT_B}:person:1"'
        assert etag_a != etag_b

    def test_cross_tenant_revalidation_never_304s(self, tables, views_handler, lambda_context):
        """Tenant A's ETag presented inside tenant B's session (a browser
        cache survives an active-tenant switch on the tenant-invariant
        resolve URL) MUST get 200 with tenant B's body — a 304 here would
        validate tenant A's cached bytes as fresh for tenant B."""
        definition_a = _definition(header={"titleBinding": "tenantABinding"})
        definition_b = _definition(header={"titleBinding": "tenantBBinding"})
        _publish_view(views_handler, lambda_context, definition=definition_a, tenant_id=_TENANT_A)
        _publish_view(views_handler, lambda_context, definition=definition_b, tenant_id=_TENANT_B)
        etag_a = _headers(_resolve(views_handler, lambda_context, tenant_id=_TENANT_A))["ETag"]

        response = _resolve(
            views_handler, lambda_context, tenant_id=_TENANT_B, if_none_match=etag_a
        )

        assert response["statusCode"] == 200
        assert _body(response)["data"]["body"] == definition_b


class TestResolveReadCount:
    """The read budget pinned structurally: the views-repo call list is EXACTLY pinned
    — never more than two ``get_active`` point-reads, no draft/version reads.
    The spy wraps ``resolve_view._repository`` (the ViewsRepository) only;
    the no-catalog property holds by module imports — resolve_view imports no
    catalog repository surface at all."""

    @pytest.fixture
    def repo_calls(self, views_modules, monkeypatch):
        """Record EVERY ViewsRepository method call the resolve route makes."""
        module = views_modules["resolve_view"]
        real = module._repository
        calls: list[tuple[str, tuple]] = []

        class _RecordingRepository:
            def __getattr__(self, name):
                attr = getattr(real, name)
                if not callable(attr):
                    return attr

                def _record(*args, **kwargs):
                    calls.append((name, args))
                    return attr(*args, **kwargs)

                return _record

        monkeypatch.setattr(module, "_repository", _RecordingRepository())
        return calls

    def test_tenant_hit_is_one_point_read(self, tables, views_handler, lambda_context, repo_calls):
        _publish_view(views_handler, lambda_context)
        repo_calls.clear()  # setup used the real routes; count resolve only

        response = _resolve(views_handler, lambda_context)

        assert response["statusCode"] == 200
        assert repo_calls == [("get_active", (_TENANT_A, "person"))]

    def test_platform_hit_is_two_point_reads(
        self, tables, views_handler, lambda_context, repo_calls
    ):
        _seed_system_active()

        response = _resolve(views_handler, lambda_context)

        assert _body(response)["data"]["rung"] == "platform"
        assert repo_calls == [
            ("get_active", (_TENANT_A, "person")),
            ("get_active", (SYSTEM_TENANT_ID, "person")),
        ]

    def test_fallback_is_two_point_reads(self, tables, views_handler, lambda_context, repo_calls):
        response = _resolve(views_handler, lambda_context)

        assert _body(response)["data"]["rung"] == "fallback"
        assert repo_calls == [
            ("get_active", (_TENANT_A, "person")),
            ("get_active", (SYSTEM_TENANT_ID, "person")),
        ]

    def test_bogus_type_never_reads_the_catalog(
        self, tables, views_handler, lambda_context, repo_calls
    ):
        """The hot path skips the type catalog by design — a bogus type is
        exactly the two ladder reads, nothing else."""
        response = _resolve(views_handler, lambda_context, "ghost-type")

        assert response["statusCode"] == 200
        assert repo_calls == [
            ("get_active", (_TENANT_A, "ghost-type")),
            ("get_active", (SYSTEM_TENANT_ID, "ghost-type")),
        ]


class TestResolveTelemetry:
    """One rung count metric + one structured log line
    per resolve — including the 304 steady state."""

    @pytest.fixture
    def telemetry(self, views_modules, monkeypatch):
        module = views_modules["resolve_view"]
        spies = {"metrics": MagicMock(), "logger": MagicMock()}
        monkeypatch.setattr(module, "metrics", spies["metrics"])
        monkeypatch.setattr(module, "logger", spies["logger"])
        return spies

    @pytest.mark.parametrize(
        "setup,expected_metric,expected_rung",
        [
            ("tenant", "ViewResolutionRungTenant", "tenant"),
            ("platform", "ViewResolutionRungPlatform", "platform"),
            ("fallback", "ViewResolutionRungFallback", "fallback"),
        ],
        ids=["tenant", "platform", "fallback"],
    )
    def test_each_rung_counts_its_metric(
        self,
        tables,
        views_handler,
        lambda_context,
        telemetry,
        setup,
        expected_metric,
        expected_rung,
    ):
        if setup == "tenant":
            _publish_view(views_handler, lambda_context)
        elif setup == "platform":
            _seed_system_active()

        response = _resolve(views_handler, lambda_context)

        assert _body(response)["data"]["rung"] == expected_rung
        telemetry["metrics"].add_metric.assert_called_once_with(
            name=expected_metric, unit=MetricUnit.Count, value=1
        )

    def test_one_structured_log_line_per_resolve(
        self, tables, views_handler, lambda_context, telemetry
    ):
        _publish_view(views_handler, lambda_context)

        _resolve(views_handler, lambda_context)

        telemetry["logger"].info.assert_called_once()
        kwargs = telemetry["logger"].info.call_args.kwargs
        assert kwargs == {
            "entity_type_id": "person",
            "rung": "tenant",
            "scope": "tenant",
            "version": 1,
            "revalidated": False,
        }

    def test_304_still_records_rung_and_flags_revalidated(
        self, tables, views_handler, lambda_context, telemetry
    ):
        _publish_view(views_handler, lambda_context)

        response = _resolve(
            views_handler, lambda_context, if_none_match='"tenant:tenant-a:person:1"'
        )

        assert response["statusCode"] == 304
        telemetry["metrics"].add_metric.assert_called_once_with(
            name="ViewResolutionRungTenant", unit=MetricUnit.Count, value=1
        )
        assert telemetry["logger"].info.call_args.kwargs["revalidated"] is True
