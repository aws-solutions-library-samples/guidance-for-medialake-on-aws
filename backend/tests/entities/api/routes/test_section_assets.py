"""Route tests — GET /entities/{id}/sections/assets.

Drives the real Lambda entry (``api_middleware`` → resolver → route) with the
REAL request context built from event claims, over a moto DynamoDB entities
table (the existence gate); the OpenSearch section gateway is mocked (its
query bodies are pinned by the gateway suite).

Covers: the param validation matrix (typed 400s — malformed ``predicates``
JSON / non-object / >10 keys / non-scalar values, sort/order whitelist,
pageSize bounds, bad cursors), chip-filter threading (``assetType`` +
``predicates`` reach the gateway verbatim), 404 on absent/soft-deleted/
cross-tenant entities, camelCase row shaping with verbatim ``predicates``
and ``metadata``, tombstone pass-through, honest empty, cursor round-trip,
``meta.summary.total``, ``Cache-Control: private``, and the Neptune-never pins (call-list + static import scan).

Permission is EDGE-ONLY: the authorizer table gates the route on
``entities:read`` (pinned in tests/auth); the entities API Lambda has no
in-Lambda permission check — consistent with the domain precedent.
"""

import base64
import json
from pathlib import Path
from unittest.mock import patch

import api.handler  # noqa: F401 — triggers route registration with the resolver
import boto3
import pytest
from moto import mock_aws

_REPO_ROOT = Path(__file__).resolve().parents[5]

ENTITIES_TABLE = "test-entities-table"

_TENANT_A = "tenant-a"
_TENANT_B = "tenant-b"

_EMPTY_PAGE = ([], None, 0)


def _doc(
    i: int = 0,
    *,
    tombstone: bool = False,
    predicates: dict | None = None,
    entity_status: str | None = "active",
) -> dict:
    """One asset-sourced relationship document."""
    doc = {
        "tenant_id": _TENANT_A,
        "relationship_id": f"rel-{i}",
        "relationship_type": "depicts",
        "source_id": f"asset-{i}",
        "source_type": "asset",
        "target_id": "ent-1",
        "edge_metadata": {"note": f"note-{i}"},
        "created_at": f"2026-01-0{i + 1}T00:00:00Z",
        "created_by": "user-1",
        "source_display": {
            "title": f"Clip {i}",
            "thumbnail": f"s3://thumbs/asset-{i}.jpg",
            "type": "video",
            "tombstone": tombstone,
        },
        "predicates": predicates if predicates is not None else {"scene": f"scene-{i}"},
    }
    if entity_status is not None:
        doc["target_display"] = {"title": "Entity", "status": entity_status}
    return doc


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", ENTITIES_TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", ENTITIES_TABLE)


@pytest.fixture(autouse=True)
def mock_rows():
    """Stub the section gateway (no OpenSearch here); default = honest empty."""
    with patch("routes.section_assets.section_asset_rows", return_value=_EMPTY_PAGE) as mock:
        yield mock


@pytest.fixture
def tables():
    """Moto entities table with reset repository connection caches."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=ENTITIES_TABLE,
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

        import infra.repositories as _entities_repo_mod

        _entities_repo_mod._dynamodb_resource = None
        _entities_repo_mod._dynamodb_client = None

        yield ddb

        _entities_repo_mod._dynamodb_resource = None
        _entities_repo_mod._dynamodb_client = None


def _event(
    entity_id: str,
    *,
    tenant_id: str = _TENANT_A,
    permissions: str = "entities:read",
    query: dict | None = None,
) -> dict:
    claims = {"custom:tenant_id": tenant_id, "sub": "user-1"}
    if permissions:
        claims["custom:permissions"] = permissions
    return {
        "httpMethod": "GET",
        "path": f"/entities/{entity_id}/sections/assets",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"entity_id": entity_id},
        "queryStringParameters": query if query is not None else {},
        "requestContext": {
            "authorizer": {"claims": claims},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _get(lambda_context, entity_id: str = "ent-1", query: dict | None = None, **kwargs) -> dict:
    from api.handler import handler

    return handler(_event(entity_id, query=query or {}, **kwargs), lambda_context)


def _put_entity(tenant_id: str, entity_id: str, *, status: str = "active") -> None:
    boto3.resource("dynamodb", region_name="us-east-1").Table(ENTITIES_TABLE).put_item(
        Item={
            "PK": f"TENANT#{tenant_id}#ENTITY#{entity_id}",
            "SK": "CORE",
            "entity_id": entity_id,
            "name": "Somewhere",
            "entity_type_id": "location",
            "status": status,
        }
    )


def _body(response) -> dict:
    return json.loads(response["body"])


def _headers(response) -> dict:
    headers = dict(response.get("headers") or {})
    for key, values in (response.get("multiValueHeaders") or {}).items():
        if key not in headers and values:
            headers[key] = values[0] if isinstance(values, list) else values
    return headers


def _encode_cursor(search_after: list) -> str:
    return base64.urlsafe_b64encode(json.dumps(search_after).encode()).decode()


# ---------------------------------------------------------------------------
# Param validation matrix — all typed 400s, validation-first
# ---------------------------------------------------------------------------


class TestValidation:
    @pytest.mark.parametrize(
        "query",
        [
            # predicates: malformed JSON / non-object / bounds / non-scalars
            {"predicates": "{not json"},
            {"predicates": "[1, 2]"},
            {"predicates": '"scene"'},
            {"predicates": "42"},
            {"predicates": json.dumps({f"k{i}": i for i in range(11)})},  # >10 keys
            {"predicates": json.dumps({"scene": {"nested": 1}})},
            {"predicates": json.dumps({"scene": ["a", "b"]})},
            {"predicates": json.dumps({"scene": None})},
            # sort/order whitelist
            {"sort": "name"},
            {"order": "up"},
            # pageSize bounds — typed 400, never a silent clamp
            {"pageSize": "0"},
            {"pageSize": "101"},
            {"pageSize": "abc"},
            # cursors that don't round-trip to a search_after array
            {"cursor": "not-base64!!!"},
            {"cursor": base64.urlsafe_b64encode(b'{"a": 1}').decode()},
        ],
    )
    def test_bad_params_are_typed_400s(self, tables, lambda_context, mock_rows, query):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, query=query)

        assert response["statusCode"] == 400, response["body"]
        assert mock_rows.call_count == 0  # validation-first: no read happens

    def test_defaults_no_filters_page_size_25_created_at_desc(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        mock_rows.assert_called_once_with(
            _TENANT_A,
            "ent-1",
            asset_type=None,
            predicates=None,
            sort_field="created_at",
            sort_order="desc",
            page_size=25,
            search_after=None,
            search=None,
        )

    def test_chip_filters_thread_to_gateway_verbatim(self, tables, lambda_context, mock_rows):
        """assetType (fixed type chip) + predicates (saved-filter chip)
        reach the gateway exactly as validated — field names untouched."""
        _put_entity(_TENANT_A, "ent-1")
        predicates = {"scene": "night", "camera_id": "A", "take": 3, "approved": True}

        response = _get(
            lambda_context,
            query={
                "assetType": "video",
                "predicates": json.dumps(predicates),
                "sort": "title",
                "order": "asc",
                "pageSize": "10",
            },
        )

        assert response["statusCode"] == 200, response["body"]
        kwargs = mock_rows.call_args.kwargs
        assert kwargs["asset_type"] == "video"
        assert kwargs["predicates"] == predicates
        assert kwargs["sort_field"] == "title"
        assert kwargs["sort_order"] == "asc"
        assert kwargs["page_size"] == 10

    @pytest.mark.parametrize(("raw", "expected"), [("  sunset  ", "sunset"), ("   ", None)])
    def test_search_is_trimmed_and_blank_means_none(
        self, tables, lambda_context, mock_rows, raw, expected
    ):
        """Word search over the asset title and string predicate values."""
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, query={"search": raw})

        assert response["statusCode"] == 200, response["body"]
        assert mock_rows.call_args.kwargs["search"] == expected

    def test_empty_predicates_object_means_no_filter(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, query={"predicates": "{}"})

        assert response["statusCode"] == 200, response["body"]
        assert mock_rows.call_args.kwargs["predicates"] is None

    def test_ten_predicate_keys_are_accepted(self, tables, lambda_context, mock_rows):
        """The bound is >10, not >=10."""
        _put_entity(_TENANT_A, "ent-1")
        predicates = {f"k{i}": i for i in range(10)}

        response = _get(lambda_context, query={"predicates": json.dumps(predicates)})

        assert response["statusCode"] == 200, response["body"]
        assert mock_rows.call_args.kwargs["predicates"] == predicates


# ---------------------------------------------------------------------------
# Existence gate — 404 absent / soft-deleted / cross-tenant (before any read)
# ---------------------------------------------------------------------------


class TestExistence:
    def test_absent_entity_404s_and_gateway_never_called(self, tables, lambda_context, mock_rows):
        response = _get(lambda_context, "ent-missing")

        assert response["statusCode"] == 404
        assert mock_rows.call_count == 0

    def test_a_trash_entry_still_opens(self, tables, lambda_context, mock_rows):
        """A trashed entity's page is read-only, not a 404."""
        _put_entity(_TENANT_A, "ent-1", status="deleted")

        response = _get(lambda_context)

        assert response["statusCode"] == 200

    def test_tenant_isolation_other_tenants_entity_unreachable(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_B, "ent-b")

        response = _get(lambda_context, "ent-b", tenant_id=_TENANT_A)

        assert response["statusCode"] == 404
        assert mock_rows.call_count == 0


# ---------------------------------------------------------------------------
# Row shaping — camelCase display, verbatim predicates/metadata, tombstones
# ---------------------------------------------------------------------------


class TestRowShaping:
    def test_row_shape_camelcase(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 1)

        response = _get(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        items = _body(response)["data"]["items"]
        assert items == [
            {
                "relationshipId": "rel-0",
                "assetId": "asset-0",
                "relationshipType": "depicts",
                "entityStatus": "active",
                "display": {
                    "title": "Clip 0",
                    "thumbnail": "s3://thumbs/asset-0.jpg",
                    "assetType": "video",
                    "tombstone": False,
                },
                "predicates": {"scene": "scene-0"},
                "metadata": {"note": "note-0"},
                "createdAt": "2026-01-01T00:00:00Z",
            }
        ]

    def test_predicates_keys_ride_verbatim_no_case_conversion(
        self, tables, lambda_context, mock_rows
    ):
        """Predicate field ids are user-authored — snake_case keys must reach
        the wire untouched (the saved-filter chips round-trip on them)."""
        _put_entity(_TENANT_A, "ent-1")
        predicates = {"camera_id": "A", "shot_kind": "wide"}
        mock_rows.return_value = ([_doc(0, predicates=predicates)], None, 1)

        items = _body(_get(lambda_context))["data"]["items"]

        assert items[0]["predicates"] == predicates

    def test_tombstone_flag_passes_through_never_filtered(self, tables, lambda_context, mock_rows):
        """A dangling asset renders as a tombstone row with its retained
        snapshot — present, flagged, never a live 404 link."""
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0, tombstone=True), _doc(1)], None, 2)

        items = _body(_get(lambda_context))["data"]["items"]

        assert len(items) == 2  # never filtered
        assert items[0]["display"]["tombstone"] is True
        assert items[0]["display"]["title"] == "Clip 0"  # retained snapshot
        assert items[1]["display"]["tombstone"] is False

    @pytest.mark.parametrize("status", ["active", "trashed", "gone"])
    def test_entity_status_passes_through_camelcase(
        self, tables, lambda_context, mock_rows, status
    ):
        """A Trash entry's asset rows say so (``entityStatus``), so the UI can show it."""
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0, entity_status=status)], None, 1)

        items = _body(_get(lambda_context))["data"]["items"]

        assert items[0]["entityStatus"] == status
        assert "entity_status" not in items[0]

    def test_a_row_projected_before_the_field_existed_reads_null(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0, entity_status=None)], None, 1)

        items = _body(_get(lambda_context))["data"]["items"]

        assert items[0]["entityStatus"] is None

    def test_honest_empty_zero_instances(self, tables, lambda_context, mock_rows):
        """Zero instances → 200 with an empty page, never an absent
        section, never a 404."""
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([], None, 0)

        response = _get(lambda_context)

        assert response["statusCode"] == 200
        body = _body(response)
        assert body["data"]["items"] == []
        assert body["data"]["pagination"]["nextCursor"] is None
        assert body["data"]["pagination"]["hasMore"] is False
        assert body["meta"]["summary"]["total"] == 0


# ---------------------------------------------------------------------------
# Pagination — opaque cursor round-trip + total in meta
# ---------------------------------------------------------------------------


class TestPagination:
    def test_cursor_round_trip(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        returned_next = [1700000000001, "rel-1"]
        mock_rows.return_value = ([_doc(0), _doc(1)], returned_next, 5)

        response = _get(lambda_context, query={"cursor": _encode_cursor([1699999999999, "rel-x"])})

        assert mock_rows.call_args.kwargs["search_after"] == [1699999999999, "rel-x"]
        pagination = _body(response)["data"]["pagination"]
        assert pagination["hasMore"] is True
        decoded = json.loads(base64.urlsafe_b64decode(pagination["nextCursor"].encode()).decode())
        assert decoded == returned_next

    def test_total_is_hits_total_in_meta(self, tables, lambda_context, mock_rows):
        """Count=list: total arrives with the section's own
        filtered query, on meta.summary (paginated_response's extra-meta
        path); the data block keeps the platform pagination shape."""
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 42)

        body = _body(_get(lambda_context))

        assert body["meta"]["summary"]["total"] == 42
        assert body["data"]["pagination"] == {
            "nextCursor": None,
            "hasMore": False,
            "pageSize": 25,
        }


# ---------------------------------------------------------------------------
# Response headers + edge-only permission note
# ---------------------------------------------------------------------------


class TestResponseContract:
    def test_cache_control_private(self, tables, lambda_context):
        """Per-principal rows: private caching only (1.3/1.5 pattern)."""
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context)

        assert response["statusCode"] == 200
        assert _headers(response).get("Cache-Control") == "private"

    def test_no_in_lambda_permission_check(self, tables, lambda_context):
        """Permission is EDGE-ONLY (authorizer gates entities:read — pinned in
        tests/auth). The entities API has no in-Lambda check, consistent with
        the domain precedent: a claims set with no permissions still reads."""
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, permissions="")

        assert response["statusCode"] == 200


# ---------------------------------------------------------------------------
# Neptune-never pins (call-list + static import scan)
# ---------------------------------------------------------------------------


class TestNeptuneNever:
    def test_call_list_is_existence_read_plus_one_gateway_call(
        self, tables, lambda_context, mock_rows, monkeypatch
    ):
        """The ONLY infra calls a section read makes are the repository
        existence gate and the ONE section-gateway query (1.3 read-count
        style: the call list is pinned exactly)."""
        import routes.section_assets as route_mod

        calls: list[tuple] = []
        real_repository = route_mod._repository

        class _SpyRepository:
            def __getattr__(self, name):
                attr = getattr(real_repository, name)
                if not callable(attr):
                    return attr

                def _wrapped(*args, **kwargs):
                    calls.append((f"repository.{name}", args))
                    return attr(*args, **kwargs)

                return _wrapped

        def _spy_gateway(*args, **kwargs):
            calls.append(("gateway.section_asset_rows", args))
            return ([_doc(0)], None, 1)

        monkeypatch.setattr(route_mod, "_repository", _SpyRepository())
        mock_rows.side_effect = _spy_gateway
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        assert calls == [
            ("repository.get", (_TENANT_A, "ent-1")),
            ("gateway.section_asset_rows", (_TENANT_A, "ent-1")),
        ]

    def test_module_source_has_no_neptune_or_graph_imports(self):
        """Structural pin: neither the route module nor its shared parsing
        helper imports any Neptune/graph surface (kept honest: every import
        statement of the exact modules the route executes, via ast)."""
        import ast

        for name in ("section_assets", "section_common"):
            source = (
                _REPO_ROOT / "backend" / "src" / "entities" / "api" / "routes" / f"{name}.py"
            ).read_text(encoding="utf-8")
            imported: list[str] = []
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    imported.append(module)
                    imported.extend(f"{module}.{alias.name}" for alias in node.names)
            for target in imported:
                lowered = target.lower()
                for forbidden in ("neptune", "graph_gateway", "lineage_traversal", "graph_client"):
                    assert forbidden not in lowered, f"{name} imports {target}"
