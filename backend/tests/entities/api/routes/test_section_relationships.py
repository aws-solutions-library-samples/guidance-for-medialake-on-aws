"""Route tests — GET /entities/{id}/sections/relationships.

Drives the real Lambda entry (``api_middleware`` → resolver → route) with the
REAL request context built from event claims, over a moto DynamoDB entities
table (the existence gate); the OpenSearch section gateway is mocked (its
query bodies are pinned by the gateway suite).

Covers: the param validation matrix (typed 400s — required
relationshipType/direction, sort/order whitelist, pageSize bounds, bad
cursors), 404 on absent/soft-deleted/cross-tenant entities, camelCase row
shaping with the counterpart side per direction, tombstone pass-through,
honest empty, cursor round-trip (encode → decode → the gateway receives the
array), ``meta.summary.total``, ``Cache-Control: private``, and the Neptune-never pins (call-list + static import scan).

Permission is EDGE-ONLY: the authorizer table gates the route on
``entities:read`` (pinned in tests/auth); the entities API Lambda has no
in-Lambda permission check — consistent with the domain precedent — which
``test_no_in_lambda_permission_check`` documents.
"""

import base64
import json
from decimal import Decimal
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
    target_tombstone: bool = False,
    source_tombstone: bool = False,
    metadata: dict | None = None,
) -> dict:
    """One 1.4 relationship projection document (carries BOTH display sides)."""
    return {
        "tenant_id": _TENANT_A,
        "relationship_id": f"rel-{i}",
        "relationship_type": "partOf",
        "source_id": f"ent-src-{i}",
        "source_type": "location",
        "target_id": f"ent-tgt-{i}",
        "target_type": "location",
        "edge_metadata": metadata if metadata is not None else {"role": f"role-{i}"},
        "created_at": f"2026-01-0{i + 1}T00:00:00Z",
        "created_by": "user-1",
        "source_display": {
            "title": f"Source {i}",
            "subtitle": f"Src sub {i}",
            "thumbnail": f"s3://thumbs/src-{i}.jpg",
            "type": "location",
            "tombstone": source_tombstone,
        },
        "target_display": {
            "title": f"Target {i}",
            "subtitle": f"Tgt sub {i}",
            "thumbnail": f"s3://thumbs/tgt-{i}.jpg",
            "type": "location",
            "tombstone": target_tombstone,
        },
    }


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
    with patch(
        "routes.section_relationships.section_relationship_rows", return_value=_EMPTY_PAGE
    ) as mock:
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
        "path": f"/entities/{entity_id}/sections/relationships",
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


_VALID_QUERY = {"relationshipType": "partOf", "direction": "outgoing"}


def _get(lambda_context, entity_id: str = "ent-1", query: dict | None = None, **kwargs) -> dict:
    from api.handler import handler

    merged = dict(_VALID_QUERY)
    if query is not None:
        merged = query
    return handler(_event(entity_id, query=merged, **kwargs), lambda_context)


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
            # direction required ∈ {incoming, outgoing}
            {"relationshipType": "partOf"},
            {"relationshipType": "partOf", "direction": "sideways"},
            {"relationshipType": "partOf", "direction": ""},
            # relationshipType required (sections are grouped by type —)
            {"direction": "outgoing"},
            {"relationshipType": "", "direction": "outgoing"},
            {"relationshipType": "   ", "direction": "outgoing"},
            # sort/order whitelist
            {**_VALID_QUERY, "sort": "name"},
            {**_VALID_QUERY, "order": "up"},
            # pageSize bounds — typed 400, never a silent clamp
            {**_VALID_QUERY, "pageSize": "0"},
            {**_VALID_QUERY, "pageSize": "101"},
            {**_VALID_QUERY, "pageSize": "abc"},
            # cursors that don't round-trip to a search_after array
            {**_VALID_QUERY, "cursor": "not-base64!!!"},
            {**_VALID_QUERY, "cursor": base64.urlsafe_b64encode(b'{"a": 1}').decode()},
            {**_VALID_QUERY, "cursor": base64.urlsafe_b64encode(b"[]").decode()},
            {**_VALID_QUERY, "cursor": base64.urlsafe_b64encode(b'[{"x": 1}]').decode()},
        ],
    )
    def test_bad_params_are_typed_400s(self, tables, lambda_context, mock_rows, query):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, query=query)

        assert response["statusCode"] == 400, response["body"]
        assert mock_rows.call_count == 0  # validation-first: no read happens

    def test_defaults_page_size_25_created_at_desc(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        mock_rows.assert_called_once_with(
            _TENANT_A,
            "ent-1",
            "partOf",
            "outgoing",
            sort_field="created_at",
            sort_order="desc",
            page_size=25,
            search_after=None,
            counterpart_types=None,
        )

    def test_explicit_params_thread_to_gateway(self, tables, lambda_context, mock_rows):
        """previewSize is a client concern: a preview is just pageSize=N."""
        _put_entity(_TENANT_A, "ent-1")

        response = _get(
            lambda_context,
            query={
                **_VALID_QUERY,
                "direction": "incoming",
                "sort": "title",
                "order": "asc",
                "pageSize": "3",
            },
        )

        assert response["statusCode"] == 200, response["body"]
        kwargs = mock_rows.call_args.kwargs
        assert mock_rows.call_args.args == (_TENANT_A, "ent-1", "partOf", "incoming")
        assert kwargs["sort_field"] == "title"
        assert kwargs["sort_order"] == "asc"
        assert kwargs["page_size"] == 3

    def test_counterpart_types_thread_to_gateway_deduped_in_order(
        self, tables, lambda_context, mock_rows
    ):
        """`relationshipProfile.counterpartTypes`: `mentions` on an interview reaches
        person AND location; the section that wants the people passes the filter."""
        _put_entity(_TENANT_A, "ent-1")

        response = _get(
            lambda_context,
            query={**_VALID_QUERY, "counterpartTypes": " person, organization ,person,, "},
        )

        assert response["statusCode"] == 200, response["body"]
        assert mock_rows.call_args.kwargs["counterpart_types"] == ["person", "organization"]

    def test_blank_counterpart_types_means_no_filter(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, query={**_VALID_QUERY, "counterpartTypes": " , ,"})

        assert response["statusCode"] == 200, response["body"]
        assert mock_rows.call_args.kwargs["counterpart_types"] is None

    def test_too_many_counterpart_types_is_a_typed_400(self, tables, lambda_context, mock_rows):
        """Never a silent truncation — that would filter to a set the caller did not ask for."""
        _put_entity(_TENANT_A, "ent-1")

        response = _get(
            lambda_context,
            query={**_VALID_QUERY, "counterpartTypes": ",".join(f"t{i}" for i in range(11))},
        )

        assert response["statusCode"] == 400, response["body"]
        assert mock_rows.call_count == 0

    def test_page_size_100_is_accepted(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, query={**_VALID_QUERY, "pageSize": "100"})

        assert response["statusCode"] == 200, response["body"]
        assert mock_rows.call_args.kwargs["page_size"] == 100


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
# Row shaping — camelCase, counterpart side per direction, tombstones ride
# ---------------------------------------------------------------------------


class TestRowShaping:
    def test_outgoing_counterpart_is_target_side(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 1)

        response = _get(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        items = _body(response)["data"]["items"]
        assert items == [
            {
                "relationshipId": "rel-0",
                "relationshipType": "partOf",
                "direction": "outgoing",
                "counterpart": {
                    "entityId": "ent-tgt-0",
                    "title": "Target 0",
                    "subtitle": "Tgt sub 0",
                    "thumbnail": "s3://thumbs/tgt-0.jpg",
                    # A binding thumbnail is a curated image — no asset type.
                    "thumbnailAssetType": None,
                    "thumbnailAssetId": None,
                    "primaryAssetEdge": None,
                    "entityTypeId": "location",
                    "tombstone": False,
                    "status": None,  # this doc carries no display.status
                    # No geo display role on this projected block → nothing to plot.
                    "geo": None,
                },
                "metadata": {"role": "role-0"},
                "createdAt": "2026-01-01T00:00:00Z",
                "createdBy": "user-1",
                # No ``linked_by`` block on this document, so no named writer.
                "linkedBy": None,
            }
        ]

    def test_incoming_counterpart_is_source_side(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 1)

        response = _get(lambda_context, query={**_VALID_QUERY, "direction": "incoming"})

        counterpart = _body(response)["data"]["items"][0]["counterpart"]
        assert counterpart["entityId"] == "ent-src-0"
        assert counterpart["title"] == "Source 0"
        assert _body(response)["data"]["items"][0]["direction"] == "incoming"

    def test_link_provenance_rides_the_row(self, tables, lambda_context, mock_rows):
        """The relationship table's trailing provenance column.

        ``created_by`` was already on the 1.4 projection document
        (``build_relationship_doc``, a mapped ``keyword`` on
        ``entities-relationships-*``, so it rides ``_source``) — only the row
        shaping was missing. Nothing else is added: ``model_id`` /
        ``confidence`` / run ids are metadata-VERSION fields and do not exist
        on an edge, so the renderer's provenance is an actor and a date.
        """
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 1)

        item = _body(_get(lambda_context))["data"]["items"][0]

        assert item["createdBy"] == "user-1"
        assert item["createdAt"] == "2026-01-01T00:00:00Z"
        assert "modelId" not in item
        assert "confidence" not in item

    def test_link_provenance_is_none_when_the_document_carries_none(
        self, tables, lambda_context, mock_rows
    ):
        """A document projected before ``created_by`` was populated answers
        ``None``, never a fabricated actor — the renderer then says the author
        is unknown rather than rendering a blank cell."""
        _put_entity(_TENANT_A, "ent-1")
        doc = _doc(0)
        del doc["created_by"]
        mock_rows.return_value = ([doc], None, 1)

        assert _body(_get(lambda_context))["data"]["items"][0]["createdBy"] is None

    def test_the_named_writer_rides_the_row(self, tables, lambda_context, mock_rows):
        """``createdBy`` is a bare id. ``linkedBy`` says what it names: the actor's type
        and, for a pipeline, its name when the link was written and the run to open."""
        _put_entity(_TENANT_A, "ent-1")
        doc = _doc(0)
        doc["linked_by"] = {
            "type": "pipeline",
            "id": "pipe-1",
            "name": "Live interviews",
            "execution_id": "exec-9",
        }
        mock_rows.return_value = ([doc], None, 1)

        item = _body(_get(lambda_context))["data"]["items"][0]

        assert item["linkedBy"] == {
            "type": "pipeline",
            "id": "pipe-1",
            "name": "Live interviews",
            "executionId": "exec-9",
        }

    def test_a_person_who_linked_is_named_for_every_reader(self, tables, lambda_context, mock_rows):
        """A person's stamp carries an id, not a name. The service names them on its own
        identity, so a reader without ``users:list`` gets the name too. One directory read
        covers the page, however many rows the same person made."""
        import routes.section_relationships as route_mod

        _put_entity(_TENANT_A, "ent-1")
        docs = [_doc(0), _doc(1), _doc(2)]
        for doc, user in zip(docs, ("user-1", "user-1", "user-2"), strict=True):
            doc["linked_by"] = {"type": "user", "id": user, "name": "", "execution_id": ""}
        mock_rows.return_value = (docs, None, 3)

        with patch.object(
            route_mod.people_directory, "names_of", return_value={"user-1": "Ada Example"}
        ) as names_of:
            items = _body(_get(lambda_context))["data"]["items"]

        assert [item["linkedBy"]["name"] for item in items] == ["Ada Example", "Ada Example", ""]
        assert names_of.call_count == 1
        tenant_id, asked = names_of.call_args.args
        assert tenant_id == _TENANT_A
        assert sorted(asked) == ["user-1", "user-1", "user-2"]

    def test_the_directory_is_not_read_when_no_person_needs_a_name(
        self, tables, lambda_context, mock_rows
    ):
        """A pipeline's name is on the link already, and a row with no author names
        nobody: neither is worth a call to another service."""
        import routes.section_relationships as route_mod

        _put_entity(_TENANT_A, "ent-1")
        named = _doc(0)
        named["linked_by"] = {"type": "pipeline", "id": "p", "name": "Live", "execution_id": ""}
        mock_rows.return_value = ([named, _doc(1)], None, 2)

        with patch.object(route_mod.people_directory, "names_of") as names_of:
            items = _body(_get(lambda_context))["data"]["items"]

        names_of.assert_not_called()
        assert items[0]["linkedBy"]["name"] == "Live"
        assert items[1]["linkedBy"] is None

    @pytest.mark.parametrize(
        "block",
        [None, {}, {"type": "", "id": "legacy-id", "name": "", "execution_id": ""}, "nope"],
    )
    def test_the_named_writer_is_none_when_the_document_cannot_say(
        self, tables, lambda_context, mock_rows, block
    ):
        """A document projected before the block existed, or a link written before
        stamping: ``None``, so the client shows no name instead of guessing from the id."""
        _put_entity(_TENANT_A, "ent-1")
        doc = _doc(0)
        if block is not None:
            doc["linked_by"] = block
        mock_rows.return_value = ([doc], None, 1)

        assert _body(_get(lambda_context))["data"]["items"][0]["linkedBy"] is None

    def test_tombstone_flag_passes_through_never_filtered(self, tables, lambda_context, mock_rows):
        """A dangling target renders as a tombstone row with its retained
        snapshot — the row is present, flagged, and carries no live link."""
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0, target_tombstone=True), _doc(1)], None, 2)

        items = _body(_get(lambda_context))["data"]["items"]

        assert len(items) == 2  # never filtered
        assert items[0]["counterpart"]["tombstone"] is True
        assert items[0]["counterpart"]["title"] == "Target 0"  # retained snapshot
        assert items[1]["counterpart"]["tombstone"] is False

    @pytest.mark.parametrize(
        ("direction", "display_key"),
        [("outgoing", "target_display"), ("incoming", "source_display")],
    )
    @pytest.mark.parametrize("status", ["active", "trashed", "gone"])
    def test_the_counterpart_status_passes_through(
        self, tables, lambda_context, mock_rows, direction, display_key, status
    ):
        """A link to Trash reads "In trash": the counterpart side's ``display.status`` rides."""
        _put_entity(_TENANT_A, "ent-1")
        doc = _doc(0)
        doc[display_key]["status"] = status
        mock_rows.return_value = ([doc], None, 1)

        response = _get(
            lambda_context, query={"relationshipType": "partOf", "direction": direction}
        )

        counterpart = _body(response)["data"]["items"][0]["counterpart"]
        assert counterpart["status"] == status

    def test_only_the_counterpart_side_status_is_read(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        doc = _doc(0)
        doc["source_display"]["status"] = "trashed"
        doc["target_display"]["status"] = "active"
        mock_rows.return_value = ([doc], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert counterpart["status"] == "active"  # outgoing: the target faces the page

    def test_a_doc_without_a_status_reads_null(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert counterpart["status"] is None

    def test_edge_metadata_dict_rides_verbatim(self, tables, lambda_context, mock_rows):
        """The profile's edge-metadata columns substrate: keys untouched
        (snake_case and user-authored keys survive — no case conversion)."""
        _put_entity(_TENANT_A, "ent-1")
        metadata = {"shot_role": "primary", "Custom Key": 3}
        mock_rows.return_value = ([_doc(0, metadata=metadata)], None, 1)

        items = _body(_get(lambda_context))["data"]["items"]

        assert items[0]["metadata"] == metadata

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
        """encode → decode → the gateway receives the search_after array; the
        response's nextCursor decodes back to the gateway's returned array."""
        _put_entity(_TENANT_A, "ent-1")
        returned_next = [1700000000001, "rel-1"]
        mock_rows.return_value = ([_doc(0), _doc(1)], returned_next, 5)

        response = _get(
            lambda_context,
            query={**_VALID_QUERY, "cursor": _encode_cursor([1699999999999, "rel-x"])},
        )

        assert mock_rows.call_args.kwargs["search_after"] == [1699999999999, "rel-x"]
        pagination = _body(response)["data"]["pagination"]
        assert pagination["hasMore"] is True
        decoded = json.loads(base64.urlsafe_b64decode(pagination["nextCursor"].encode()).decode())
        assert decoded == returned_next

    def test_total_is_hits_total_in_meta(self, tables, lambda_context, mock_rows):
        """Count=list: total comes with the section's own filtered
        query, on the envelope's meta.summary (paginated_response's
        extra-meta path — the data block keeps the platform pagination shape)."""
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 37)

        body = _body(_get(lambda_context))

        assert body["meta"]["summary"]["total"] == 37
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
        import routes.section_relationships as route_mod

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
            calls.append(("gateway.section_relationship_rows", args))
            return ([_doc(0)], None, 1)

        monkeypatch.setattr(route_mod, "_repository", _SpyRepository())
        mock_rows.side_effect = _spy_gateway
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        assert calls == [
            ("repository.get", (_TENANT_A, "ent-1")),
            ("gateway.section_relationship_rows", (_TENANT_A, "ent-1", "partOf", "outgoing")),
        ]

    def test_module_source_has_no_neptune_or_graph_imports(self):
        """Structural pin: neither the route module nor its shared parsing
        helper imports any Neptune/graph surface (kept honest: every import
        statement of the exact modules the route executes, via ast)."""
        import ast

        for name in ("section_relationships", "section_common"):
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


# ---------------------------------------------------------------------------
# Counterpart art enrichment — primary-asset art fills binding-less thumbnails
# ---------------------------------------------------------------------------


def _thumbless_doc(i: int = 0) -> dict:
    """A projection doc whose target display has NO binding thumbnail —
    the shape almost every entity produces (few types name a thumbnail_field)."""
    doc = _doc(i)
    doc["target_display"] = {**doc["target_display"], "thumbnail": None}
    return doc


class TestCounterpartArtEnrichment:
    """Rows without a binding thumbnail get primary-asset art from the shared
    resolver, so a person whose card shows their photo on the entities page is
    not a monogram in every relationship section."""

    @patch("routes.section_relationships.resolve_entity_art")
    def test_fills_thumbnail_and_asset_type_from_the_resolver(
        self, mock_art, tables, lambda_context, mock_rows
    ):
        from routes.thumbnail_resolution import EntityArt

        _put_entity(_TENANT_A, "ent-1")
        _put_entity(_TENANT_A, "ent-tgt-0")
        mock_rows.return_value = ([_thumbless_doc(0)], None, 1)
        mock_art.return_value = {
            "ent-tgt-0": EntityArt(
                thumbnail="/media/thumb/t/a-9/320.webp", asset_type="video", asset_id="a-9"
            )
        }

        response = _get(lambda_context)

        counterpart = _body(response)["data"]["items"][0]["counterpart"]
        assert counterpart["thumbnail"] == "/media/thumb/t/a-9/320.webp"
        assert counterpart["thumbnailAssetType"] == "video"
        assert counterpart["thumbnailAssetId"] == "a-9"

        # The resolver received the counterpart's OWN row (the repository read).
        passed_items = mock_art.call_args.args[2]
        assert [item["entity_id"] for item in passed_items] == ["ent-tgt-0"]

    @patch("routes.section_relationships.resolve_entity_art")
    def test_a_binding_thumbnail_is_left_alone(self, mock_art, tables, lambda_context, mock_rows):
        """The projection's thumbnail IS the curator's binding choice — the
        enrichment must not second-guess it, and must not even pay for the
        lookup when no row needs one."""
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 1)

        response = _get(lambda_context)

        counterpart = _body(response)["data"]["items"][0]["counterpart"]
        assert counterpart["thumbnail"] == "s3://thumbs/tgt-0.jpg"
        assert counterpart["thumbnailAssetType"] is None
        mock_art.assert_not_called()

    @patch("routes.section_relationships.resolve_entity_art")
    def test_tombstoned_counterparts_are_not_enriched(
        self, mock_art, tables, lambda_context, mock_rows
    ):
        """A tombstone renders its RETAINED snapshot — resolving fresh art
        for a deleted entity would dress up a grave."""
        _put_entity(_TENANT_A, "ent-1")
        doc = _thumbless_doc(0)
        doc["target_display"]["tombstone"] = True
        mock_rows.return_value = ([doc], None, 1)

        response = _get(lambda_context)

        assert _body(response)["data"]["items"][0]["counterpart"]["tombstone"] is True
        mock_art.assert_not_called()

    @patch("routes.section_relationships.resolve_entity_art")
    def test_resolution_fault_degrades_to_monograms_never_a_500(
        self, mock_art, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")
        _put_entity(_TENANT_A, "ent-tgt-0")
        mock_rows.return_value = ([_thumbless_doc(0)], None, 1)
        mock_art.side_effect = RuntimeError("opensearch down")

        response = _get(lambda_context)

        assert response["statusCode"] == 200
        counterpart = _body(response)["data"]["items"][0]["counterpart"]
        assert counterpart["thumbnail"] is None
        assert counterpart["thumbnailAssetType"] is None


class TestCounterpartEdgeRidesTheRow:
    """A participant's card shows the frame at the moment THEY appear.

    That needs the counterpart's OWN asset edge. This row's `metadata` says where the
    counterpart sits inside the PAGE entity's asset, which is a different claim and the
    wrong cue for a card that stands for the counterpart.
    """

    @patch("routes.section_relationships.resolve_entity_art")
    @patch("routes.section_relationships.section_relationship_rows")
    def test_the_counterpart_edge_is_shaped_onto_the_row(
        self, mock_rows, mock_art, tables, lambda_context
    ):
        from routes.thumbnail_resolution import EntityArt

        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = (
            [
                {
                    "relationship_id": "rel-1",
                    "relationship_type": "has-participant",
                    "source_id": "ent-1",
                    "target_id": "ent-p",
                    "target_display": {"title": "Marisa Holt", "type": "person"},
                    "edge_metadata": {},
                }
            ],
            None,
            1,
        )
        mock_art.return_value = {
            "ent-p": EntityArt(
                thumbnail="/media/thumb/a-1/320.webp",
                asset_type="video",
                asset_id="a-1",
                edge_relationship_id="rel-own",
                edge_relationship_type="has-participant",
                edge_start_time="00:00:43.829",
                edge_end_time=None,
            )
        }

        response = _get(lambda_context)

        counterpart = json.loads(response["body"])["data"]["items"][0]["counterpart"]
        assert counterpart["primaryAssetEdge"] == {
            "relationshipId": "rel-own",
            "relationshipType": "has-participant",
            "startTime": "00:00:43.829",
            "endTime": None,
            "guestStartTime": None,
            "parts": None,
        }

    @patch("routes.section_relationships.resolve_entity_art")
    @patch("routes.section_relationships.section_relationship_rows")
    def test_the_guest_start_and_parts_ride_the_counterpart_edge(
        self, mock_rows, mock_art, tables, lambda_context
    ):
        """An interview card in a story's parts section opens at the guest's first turn
        and draws its parts, so both ride the counterpart's own edge."""
        from routes.thumbnail_resolution import EntityArt

        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = (
            [
                {
                    "relationship_id": "rel-1",
                    "relationship_type": "part-of-story",
                    "source_id": "ent-iv",
                    "target_id": "ent-1",
                    "source_display": {"title": "Nvidia interview", "type": "interview"},
                    "metadata": {},
                }
            ],
            None,
            1,
        )
        mock_art.return_value = {
            "ent-iv": EntityArt(
                thumbnail="/media/thumb/a-1/320.webp",
                asset_type="video",
                asset_id="a-1",
                edge_relationship_id="rel-ci",
                edge_relationship_type="contains-interview",
                edge_start_time="00:02:42.000",
                edge_end_time="00:05:51.000",
                edge_guest_start_time="00:03:05.120",
                edge_parts=(
                    {"startTime": "00:02:42.000", "endTime": "00:04:00.000"},
                    {"startTime": "00:04:30.000", "endTime": "00:05:51.000"},
                ),
            )
        }

        # The parts section reads part-of-story INCOMING (interview -> story) from the story.
        response = _get(lambda_context, query={**_VALID_QUERY, "direction": "incoming"})

        items = json.loads(response["body"])["data"]["items"]
        edge = items[0]["counterpart"]["primaryAssetEdge"]
        assert edge["guestStartTime"] == "00:03:05.120"
        assert edge["parts"] == [
            {"startTime": "00:02:42.000", "endTime": "00:04:00.000"},
            {"startTime": "00:04:30.000", "endTime": "00:05:51.000"},
        ]

    @patch("routes.section_relationships.resolve_entity_art")
    @patch("routes.section_relationships.section_relationship_rows")
    def test_curated_key_art_carries_no_edge(self, mock_rows, mock_art, tables, lambda_context):
        """Explicit key art is a chosen image, never a frame of a video — so there is no
        position to cue and the field stays absent."""
        from routes.thumbnail_resolution import EntityArt

        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = (
            [
                {
                    "relationship_id": "rel-1",
                    "relationship_type": "has-participant",
                    "source_id": "ent-1",
                    "target_id": "ent-p",
                    "target_display": {"title": "Marisa Holt", "type": "person"},
                    "edge_metadata": {},
                }
            ],
            None,
            1,
        )
        mock_art.return_value = {"ent-p": EntityArt(thumbnail="/curated.jpg")}

        response = _get(lambda_context)

        counterpart = json.loads(response["body"])["data"]["items"][0]["counterpart"]
        assert counterpart["primaryAssetEdge"] is None


# ---------------------------------------------------------------------------
# Interview counterparts carry their live or final status (pipeline-state)
# ---------------------------------------------------------------------------


def _interview_doc(i: int = 0, entity_type: str = "interview") -> dict:
    """A person's ``has-participant`` row whose counterpart is an interview (or, with
    ``entity_type``, a story's row whose counterpart is a monologue or another story)."""
    doc = _doc(i)
    doc["target_type"] = entity_type
    doc["target_display"] = {**doc["target_display"], "type": entity_type}
    return doc


def _put_interview(
    entity_id: str, metadata: dict, entity_type: str = "interview", description: str | None = None
) -> None:
    """The interview's CORE row and one namespace alias per metadata key (metadata is
    assembled from the aliases' production values, never stored on CORE)."""
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(ENTITIES_TABLE)
    pk = f"TENANT#{_TENANT_A}#ENTITY#{entity_id}"
    table.put_item(
        Item={
            "PK": pk,
            "SK": "CORE",
            "entity_id": entity_id,
            "name": "On the budget",
            "entity_type_id": entity_type,
            "status": "active",
            **({"description": description} if description is not None else {}),
        }
    )
    for namespace, value in metadata.items():
        table.put_item(
            Item={
                "PK": pk,
                "SK": f"META#A#{namespace}",
                "namespace": namespace,
                "production_value": value,
            }
        )


class TestInterviewCounterpartAnalysisStatus:
    """A person's interview list shows each interview's badge, and the relationship
    projection's display snapshot has no metadata, so the route reads it off the
    interview's own row."""

    def test_carries_status_and_reason_of_an_interview(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"analysisStatus": "final", "closedReason": "stalled"})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        response = _get(lambda_context)

        counterpart = _body(response)["data"]["items"][0]["counterpart"]
        assert counterpart["analysisStatus"] == "final"
        assert counterpart["closedReason"] == "stalled"

    def test_a_live_interview_has_no_reason(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"sch-x": {"analysisStatus": "live"}})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert counterpart["analysisStatus"] == "live"
        assert counterpart["closedReason"] is None

    def test_other_counterparts_are_unchanged_and_cost_no_read(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_doc(0)], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert "analysisStatus" not in counterpart
        assert "closedReason" not in counterpart

    def test_a_read_fault_drops_the_badge_never_the_section(
        self, tables, lambda_context, mock_rows, monkeypatch
    ):
        import routes.section_relationships as route_mod

        _put_entity(_TENANT_A, "ent-1")
        mock_rows.return_value = ([_interview_doc(0)], None, 1)
        real_get = route_mod._repository.get

        def _get_or_fail(tenant_id, entity_id):
            if entity_id == "ent-tgt-0":
                raise RuntimeError("dynamodb down")
            return real_get(tenant_id, entity_id)

        monkeypatch.setattr(route_mod._repository, "get", _get_or_fail)

        response = _get(lambda_context)

        assert response["statusCode"] == 200
        assert "analysisStatus" not in _body(response)["data"]["items"][0]["counterpart"]


class TestStoryCounterpartStatusAndPartDescriptions:
    """A story page's proposal rows show the other story's live or final status, and its
    parts list shows each interview's or monologue's description (live-stories)."""

    def test_a_story_counterpart_carries_its_status(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"sch-story": {"analysisStatus": "live"}}, "story")
        mock_rows.return_value = ([_interview_doc(0, "story")], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert counterpart["analysisStatus"] == "live"
        assert counterpart["closedReason"] is None
        assert "description" not in counterpart

    def test_an_interview_part_carries_its_own_type_description(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview(
            "ent-tgt-0",
            {"sch-interview": {"analysisStatus": "final", "description": "  On chips.  "}},
            description="core text",
        )
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert counterpart["description"] == "On chips."
        assert counterpart["analysisStatus"] == "final"

    def test_a_monologue_part_carries_a_description_but_no_status(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview(
            "ent-tgt-0",
            {"sch-monologue": {"analysisStatus": "live", "description": "The anchor recaps."}},
            "monologue",
        )
        mock_rows.return_value = ([_interview_doc(0, "monologue")], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert counterpart["description"] == "The anchor recaps."
        assert "analysisStatus" not in counterpart

    def test_the_core_description_is_the_fallback(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {}, "monologue", description="From the core row.")
        mock_rows.return_value = ([_interview_doc(0, "monologue")], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert counterpart["description"] == "From the core row."

    def test_a_part_without_a_description_has_no_field(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {}, "monologue")
        mock_rows.return_value = ([_interview_doc(0, "monologue")], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert "description" not in counterpart


# ---------------------------------------------------------------------------
# targetFields: the counterpart's own fields a relationship table draws as columns
# ---------------------------------------------------------------------------


class TestCounterpartTargetFields:
    """A table column may read a field of the LINKED entity (``tableColumns``, sources
    ``target`` and ``length``). The projection's display snapshot has no metadata, so the
    route reads the named fields off the counterpart's own row."""

    def _fields(self, lambda_context, names: str) -> dict | None:
        query = {**_VALID_QUERY, "targetFields": names}
        counterpart = _body(_get(lambda_context, query=query))["data"]["items"][0]["counterpart"]
        return counterpart.get("fields")

    def test_the_named_fields_ride_the_counterpart(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"startTime": "00:40:48.512", "endTime": "00:44:47.681"})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        assert self._fields(lambda_context, "startTime,endTime") == {
            "startTime": "00:40:48.512",
            "endTime": "00:44:47.681",
        }

    def test_a_schema_keyed_document_is_read_before_the_flat_metadata(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"sch-x": {"format": "panel"}, "format": "solo"})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        assert self._fields(lambda_context, "format") == {"format": "panel"}

    def test_only_fields_with_a_value_are_sent(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview(
            "ent-tgt-0",
            {"startAt": "2026-12-11T19:00:00Z", "blank": "  ", "tags": ["a"], "shape": {"a": 1}},
        )
        mock_rows.return_value = ([_interview_doc(0, "story")], None, 1)

        assert self._fields(lambda_context, "startAt,blank,tags,shape,absent") == {
            "startAt": "2026-12-11T19:00:00Z"
        }

    def test_a_number_is_a_json_number(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"durationMinutes": 4, "score": Decimal("0.5")})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        assert self._fields(lambda_context, "durationMinutes,score") == {
            "durationMinutes": 4,
            "score": 0.5,
        }

    def test_a_counterpart_of_any_type_is_read(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"startsAt": "2026-11-03T20:00:00Z"}, entity_type="event")
        mock_rows.return_value = ([_interview_doc(0, "event")], None, 1)

        assert self._fields(lambda_context, "startsAt") == {"startsAt": "2026-11-03T20:00:00Z"}

    def test_no_fields_key_without_the_param_or_without_a_value(
        self, tables, lambda_context, mock_rows
    ):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"startTime": "00:01:00"})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        counterpart = _body(_get(lambda_context))["data"]["items"][0]["counterpart"]

        assert "fields" not in counterpart
        assert self._fields(lambda_context, "endTime") is None

    def test_the_rows_own_attributes_are_out_of_reach(self, tables, lambda_context, mock_rows):
        """Only ``metadata`` is read: a name cannot pull a key off the entity row."""
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"startTime": "00:01:00"})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        assert self._fields(lambda_context, "PK,entity_id,status,name") is None

    def test_a_tombstoned_counterpart_is_not_read(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"startTime": "00:01:00"})
        doc = _interview_doc(0)
        doc["target_display"]["tombstone"] = True
        mock_rows.return_value = ([doc], None, 1)

        assert self._fields(lambda_context, "startTime") is None

    @pytest.mark.parametrize(
        "names",
        [
            "metadata.startTime",
            "start time",
            "a/b",
            "$where",
            ",".join(f"f{i}" for i in range(25)),
        ],
    )
    def test_a_bad_name_or_too_many_is_a_typed_400(self, tables, lambda_context, mock_rows, names):
        _put_entity(_TENANT_A, "ent-1")

        response = _get(lambda_context, query={**_VALID_QUERY, "targetFields": names})

        assert response["statusCode"] == 400
        mock_rows.assert_not_called()

    def test_names_are_trimmed_and_deduplicated(self, tables, lambda_context, mock_rows):
        _put_entity(_TENANT_A, "ent-1")
        _put_interview("ent-tgt-0", {"startTime": "00:01:00"})
        mock_rows.return_value = ([_interview_doc(0)], None, 1)

        assert self._fields(lambda_context, " startTime , ,startTime") == {"startTime": "00:01:00"}


# ---------------------------------------------------------------------------
# relationshipProfile.via, the second hop
# ---------------------------------------------------------------------------


def _via_doc() -> dict:
    """A SECOND-hop document: production scene --uses-location--> location."""
    return {
        "tenant_id": _TENANT_A,
        "relationship_id": "rel-uses-1",
        "relationship_type": "uses-location",
        "source_id": "pscn-1",
        "source_type": "production-scene",
        "target_id": "loc-1",
        "target_type": "location",
        "edge_metadata": {"note": "front porch"},
        "created_at": "2026-01-02T00:00:00Z",
        "created_by": "user-1",
        "source_display": {"title": "Sc 12 pt 1", "type": "production-scene"},
        "target_display": {
            "title": "Example Street",
            "type": "location",
            "geo": {"lat": 34.05, "lon": -118.25},
        },
    }


class TestViaSecondHop:
    """A `via` section reads the second hop and names what each row was reached through."""

    _VIA_QUERY = {
        "relationshipType": "represents",
        "direction": "incoming",
        "viaRelationshipType": "uses-location",
        "viaDirection": "outgoing",
    }

    @pytest.mark.parametrize(
        "extra",
        [
            {"viaDirection": "outgoing"},
            {"viaRelationshipType": "uses-location"},
            {"viaRelationshipType": "uses-location", "viaDirection": "sideways"},
            {"viaRelationshipType": "  ", "viaDirection": "outgoing"},
        ],
    )
    def test_both_halves_or_neither(self, extra, tables, lambda_context):
        _put_entity(_TENANT_A, "ent-1")
        response = _get(lambda_context, query={**_VALID_QUERY, **extra})
        assert response["statusCode"] == 400, response["body"]

    @patch("routes.section_relationships.section_via_rows")
    def test_reads_the_second_hop_and_names_the_intermediate(
        self, mock_via, mock_rows, tables, lambda_context
    ):
        from infra.search_gateway import ViaSectionPage

        _put_entity(_TENANT_A, "ent-1")
        mock_via.return_value = ViaSectionPage(
            rows=[_via_doc()],
            next_search_after=None,
            total=1,
            intermediates={"pscn-1": {"title": "Sc 12 pt 1", "type": "production-scene"}},
            first_hop_truncated=False,
        )

        response = _get(lambda_context, query=self._VIA_QUERY)

        assert response["statusCode"] == 200, response["body"]
        # The one-hop reader is not touched on a via read.
        mock_rows.assert_not_called()
        args = mock_via.call_args.args
        assert args == (_TENANT_A, "ent-1", "represents", "incoming", "uses-location", "outgoing")
        body = _body(response)
        item = body["data"]["items"][0]
        # The row faces the SECOND hop's far side, in the second hop's direction.
        assert item["direction"] == "outgoing"
        assert item["counterpart"]["entityId"] == "loc-1"
        assert item["counterpart"]["geo"] == {"lat": 34.05, "lon": -118.25}
        assert item["metadata"] == {"note": "front porch"}
        assert item["via"] == {
            "entityId": "pscn-1",
            "title": "Sc 12 pt 1",
            "entityTypeId": "production-scene",
        }
        assert body["meta"]["summary"] == {"total": 1}

    @patch("routes.section_relationships.section_via_rows")
    def test_a_truncated_first_hop_is_said(self, mock_via, mock_rows, tables, lambda_context):
        from infra.search_gateway import ViaSectionPage

        _put_entity(_TENANT_A, "ent-1")
        mock_via.return_value = ViaSectionPage([], None, 0, {}, True)

        response = _get(lambda_context, query=self._VIA_QUERY)

        assert _body(response)["meta"]["summary"] == {"total": 0, "firstHopTruncated": True}

    @patch("routes.section_relationships.section_via_rows")
    def test_a_one_hop_read_never_takes_the_via_path(
        self, mock_via, mock_rows, tables, lambda_context
    ):
        _put_entity(_TENANT_A, "ent-1")
        _get(lambda_context)
        mock_via.assert_not_called()
        mock_rows.assert_called_once()
