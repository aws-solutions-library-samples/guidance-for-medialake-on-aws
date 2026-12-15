"""Unit tests for GET /entities/relationship-types route.

Tests cover:
- The catalog is built purely from projected rows: the reserved SYSTEM
  partition + the caller's tenant partition (no hardcoded defaults).
- Tenant rows are merged in; deprecated tenant rows excluded; system wins.
- The contract fields (sourceTypes/targetTypes/cardinality) round-trip camelCase.

The route is registered before ``GET /entities/<entity_id>`` (see handler
import order), so a 200 with the catalog shape also confirms the literal
``/entities/relationship-types`` path wins over the ``<entity_id>`` matcher.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration with the resolver
import pytest
from infra.repositories import SYSTEM_TENANT_ID


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _make_apigw_event(*, tenant_id: str = "tenant-1", user_id: str = "user-123") -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities/relationship-types",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": tenant_id, "sub": user_id}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _row(
    *,
    name: str,
    display_name: str,
    origin: str,
    status: str = "active",
    source_types: list[str] | None = None,
    target_types: list[str] | None = None,
    cardinality: str = "many_to_many",
    reverse_label: str = "",
    hierarchy: bool = False,
) -> dict:
    """Build a DynamoDB relationship-type projection row as the repository returns it."""
    return {
        "relationship_type_id": name,
        "display_name": display_name,
        "reverse_label": reverse_label,
        "source_types": source_types or [],
        "target_types": target_types or [],
        "cardinality": cardinality,
        "allow_circular": False,
        "hierarchy": hierarchy,
        "origin": origin,
        "status": status,
        "source_schema_id": f"sch-{name}",
    }


_MEMBER_OF = _row(
    name="memberOf",
    display_name="Member Of",
    origin="tenant",
    source_types=["person"],
    target_types=["organization"],
    cardinality="many_to_one",
    reverse_label="hasMember",
)


def _partitioned(system_rows: list[dict], tenant_rows: list[dict]):
    def _impl(tenant_id: str):
        return list(system_rows) if tenant_id == SYSTEM_TENANT_ID else list(tenant_rows)

    return _impl


class TestListRelationshipTypes:
    @patch("routes.list_relationship_types._repository")
    @patch("routes.list_relationship_types.get_current_context")
    def test_returns_tenant_type_with_contract_camelcase(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_relationship_types.side_effect = _partitioned([], [_MEMBER_OF])

        response = handler(_make_apigw_event(), lambda_context)

        assert response["statusCode"] == 200
        items = json.loads(response["body"])["data"]["items"]
        assert [i["id"] for i in items] == ["memberOf"]
        item = items[0]
        # camelCase contract fields
        assert item["sourceTypes"] == ["person"]
        assert item["targetTypes"] == ["organization"]
        assert item["cardinality"] == "many_to_one"
        assert item["reverseLabel"] == "hasMember"
        assert item["origin"] == "tenant"
        # Hierarchy classification rides the catalog response (default False).
        assert item["hierarchy"] is False

    @patch("routes.list_relationship_types._repository")
    @patch("routes.list_relationship_types.get_current_context")
    def test_hierarchy_flag_round_trips_to_the_wire(self, mock_ctx, mock_repo, lambda_context):
        """A hierarchy contract's RELTYPE row surfaces hierarchy=true
        in the catalog so pickers/renderers can distinguish breadcrumb types."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        part_of = _row(
            name="partOf",
            display_name="Part Of",
            origin="system",
            source_types=["location"],
            target_types=["location"],
            cardinality="many_to_one",
            reverse_label="hasPart",
            hierarchy=True,
        )
        mock_repo.list_relationship_types.side_effect = _partitioned([part_of], [])

        response = handler(_make_apigw_event(), lambda_context)

        items = json.loads(response["body"])["data"]["items"]
        assert items[0]["id"] == "partOf"
        assert items[0]["hierarchy"] is True

    @patch("routes.list_relationship_types._repository")
    @patch("routes.list_relationship_types.get_current_context")
    def test_reads_system_and_tenant_partitions(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_relationship_types.side_effect = _partitioned([], [_MEMBER_OF])

        handler(_make_apigw_event(tenant_id="tenant-1"), lambda_context)

        called = {c.args[0] for c in mock_repo.list_relationship_types.call_args_list}
        assert called == {SYSTEM_TENANT_ID, "tenant-1"}

    @patch("routes.list_relationship_types._repository")
    @patch("routes.list_relationship_types.get_current_context")
    def test_deprecated_tenant_row_excluded(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        deprecated = _row(
            name="memberOf", display_name="Member Of", origin="tenant", status="deprecated"
        )
        mock_repo.list_relationship_types.side_effect = _partitioned([], [deprecated])

        response = handler(_make_apigw_event(), lambda_context)

        items = json.loads(response["body"])["data"]["items"]
        assert "memberOf" not in {i["id"] for i in items}

    @patch("routes.list_relationship_types._repository")
    @patch("routes.list_relationship_types.get_current_context")
    def test_rows_without_type_id_are_skipped(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_relationship_types.side_effect = _partitioned(
            [], [{"display_name": "Orphan"}]
        )

        response = handler(_make_apigw_event(), lambda_context)

        assert response["statusCode"] == 200
        items = json.loads(response["body"])["data"]["items"]
        assert items == []

    @patch("routes.list_relationship_types._repository")
    @patch("routes.list_relationship_types.get_current_context")
    def test_endpoint_pairs_reach_the_wire_in_camel_case(self, mock_ctx, mock_repo, lambda_context):
        """`endpointPairs[]` is `{source, target, edgeValues}` — camelCase like every other
        key on the wire. Found live: the pair key arrived as `edge_values` because the route
        skips the recursive converter (so authored field names inside survive verbatim),
        and only the client's tolerance of both spellings hid it.

        The field names INSIDE `edgeValues` are authored identifiers and must arrive
        exactly as declared — `depictionType`, and a snake_case tenant field untouched."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        depicts = {
            **_row(
                name="depicts",
                display_name="Depicts",
                origin="system",
                source_types=["location", "person"],
                target_types=["narrative-location", "character"],
                reverse_label="depictedBy",
            ),
            "endpoint_pairs": [
                {
                    "source": "location",
                    "target": "narrative-location",
                    "edge_values": {"depictionType": "depiction"},
                },
                {
                    "source": "person",
                    "target": "character",
                    "edge_values": {"depictionType": "portrayal", "tenant_field": "kept"},
                },
            ],
        }
        mock_repo.list_relationship_types.side_effect = _partitioned([depicts], [])

        response = handler(_make_apigw_event(), lambda_context)

        assert response["statusCode"] == 200
        item = json.loads(response["body"])["data"]["items"][0]
        assert item["endpointPairs"] == [
            {
                "source": "location",
                "target": "narrative-location",
                "edgeValues": {"depictionType": "depiction"},
            },
            {
                "source": "person",
                "target": "character",
                "edgeValues": {"depictionType": "portrayal", "tenant_field": "kept"},
            },
        ]

    @patch("routes.list_relationship_types._repository")
    @patch("routes.list_relationship_types.get_current_context")
    def test_edge_fields_reach_the_wire_so_the_link_dialog_can_offer_them(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """`edgeFields[]` is what lets the link dialog render a scope select and a
        period, and it is `null` — not `[]` — for a row projected before the summary
        existed, so a client tells "declares none" from "not known"."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        depicts = {
            **_row(name="depicts", display_name="Depicts", origin="system"),
            "fields": [
                {
                    "name": "depictionScope",
                    "display_name": "Depiction Scope",
                    "type": "enum",
                    "allowed_values": ["exterior", "interior"],
                    "required": False,
                    "editable": True,
                    "system_defined": False,
                },
                {"name": "startDate", "display_name": "Start Date", "type": "date"},
            ],
        }
        legacy = _row(name="mentions", display_name="Mentions", origin="tenant")
        mock_repo.list_relationship_types.side_effect = _partitioned([depicts], [legacy])

        response = handler(_make_apigw_event(), lambda_context)

        items = {i["id"]: i for i in json.loads(response["body"])["data"]["items"]}
        assert items["depicts"]["edgeFields"] == [
            {
                "name": "depictionScope",
                "displayName": "Depiction Scope",
                "type": "enum",
                "allowedValues": ["exterior", "interior"],
                "required": False,
                "editable": True,
                "systemDefined": False,
            },
            {
                "name": "startDate",
                "displayName": "Start Date",
                "type": "date",
                "allowedValues": None,
                "required": False,
                "editable": True,
                "systemDefined": False,
            },
        ]
        assert items["mentions"]["edgeFields"] is None
