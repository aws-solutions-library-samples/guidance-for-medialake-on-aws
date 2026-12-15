"""Link-target search affordance on GET /entities.

``?relationshipType=`` resolves the relationship-type contract server-side and
constrains results to its ``target_types`` — the + Link entity picker can only
offer valid targets. Semantic search is deliberately untouched (user-ratified
scope: this affordance is for the asset detail screen's picker only).

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _event(query: dict | None = None) -> dict:
    return {
        "httpMethod": "GET",
        "path": "/entities",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _reltype_row(target_types):
    return {
        "relationship_type_id": "aboutTopic",
        "display_name": "About Topic",
        "reverse_label": "topicOf",
        "source_types": ["asset"],
        "target_types": target_types,
        "cardinality": "many_to_many",
        "allow_circular": False,
        "origin": "tenant",
        "status": "active",
        "source_schema_id": "sch-aboutTopic",
    }


def _entity(eid, etype, name):
    return {"entity_id": eid, "entity_type_id": etype, "name": name, "status": "active"}


def _fake_browse(items, next_cursor=None):
    """Stand in for ``search_gateway.browse_entities``, applying its filters.

    Browse filtering happens in OpenSearch before paging, so the stub applies the
    same type, kind and lifecycle filters the query would.
    """

    def _call(
        _tenant_id,
        *,
        entity_type=None,
        entity_types=None,
        status=None,
        identity_kind=None,
        identity_kinds=None,
        verification_state=None,
        lifecycle_states=None,
        limit=50,
        cursor=None,
    ):
        def keep(i):
            return (
                (not entity_type or i.get("entity_type_id") == entity_type)
                and (not entity_types or i.get("entity_type_id") in entity_types)
                and (not identity_kind or i.get("identity_kind") == identity_kind)
                and (not identity_kinds or i.get("identity_kind") in identity_kinds)
                and (
                    lifecycle_states is None
                    or i.get("lifecycle_state") is None
                    or i.get("lifecycle_state") in lifecycle_states
                )
            )

        return [i for i in items if keep(i)][:limit], next_cursor

    return _call


class TestLinkTargetConstraint:
    @pytest.fixture(autouse=True)
    def _browse(self):
        with patch("routes.list_entities.browse_entities") as browse:
            self.mock_browse = browse
            yield

    @patch("routes.list_entities._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_browse_mode_constrained_to_contract_target_types(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row(["topic", "place"])] if t == "tenant-1" else []
        )
        self.mock_browse.side_effect = _fake_browse(
            [
                _entity("e-1", "topic", "Topic A"),
                _entity("e-2", "person", "Person B"),  # outside the contract
                _entity("e-3", "place", "Place C"),
            ],
        )

        response = handler(_event({"relationshipType": "aboutTopic"}), lambda_context)

        assert response["statusCode"] == 200
        items = json.loads(response["body"])["data"]["items"]
        assert {i["entityId"] for i in items} == {"e-1", "e-3"}
        # disambiguation fields present on every hit
        assert all(i["name"] and i["entityTypeId"] for i in items)

    @patch("routes.list_entities._repository")
    @patch("routes.list_entities.search_entities")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_search_mode_passes_allowed_types_to_gateway(
        self, mock_ctx, mock_link_repo, mock_search, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row(["topic"])] if t == "tenant-1" else []
        )
        mock_search.return_value = [_entity("e-1", "topic", "Topic A")]
        # Hits flow through the thumbnail resolver, which reads the type catalog.
        mock_repo.list_entity_types.return_value = []

        response = handler(_event({"relationshipType": "aboutTopic", "q": "top"}), lambda_context)

        assert response["statusCode"] == 200
        assert mock_search.call_args.kwargs["entity_types"] == ["topic"]

    @patch("routes.list_entities._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_unconstrained_contract_applies_no_filter(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row([])] if t == "tenant-1" else []
        )
        self.mock_browse.side_effect = _fake_browse(
            [_entity("e-1", "topic", "A"), _entity("e-2", "person", "B")],
        )

        response = handler(_event({"relationshipType": "aboutTopic"}), lambda_context)

        items = json.loads(response["body"])["data"]["items"]
        assert {i["entityId"] for i in items} == {"e-1", "e-2"}

    @patch("routes.list_entities._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_unknown_relationship_type_404s_never_unfiltered(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        """A broken constraint must never silently return everything."""
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.return_value = []

        response = handler(_event({"relationshipType": "ghostType"}), lambda_context)

        assert response["statusCode"] == 404
        self.mock_browse.assert_not_called()

    @patch("routes.list_entities._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_explicit_type_composes_with_the_constraint(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row(["topic", "place"])] if t == "tenant-1" else []
        )
        self.mock_browse.side_effect = _fake_browse(
            [_entity("e-1", "topic", "A"), _entity("e-3", "place", "C")],
        )

        # explicit type narrows WITHIN the allowed set
        response = handler(
            _event({"relationshipType": "aboutTopic", "type": "place"}), lambda_context
        )
        items = json.loads(response["body"])["data"]["items"]
        assert [i["entityId"] for i in items] == ["e-3"]

        # explicit type OUTSIDE the allowed set yields no hits (constraint holds)
        response = handler(
            _event({"relationshipType": "aboutTopic", "type": "person"}), lambda_context
        )
        assert json.loads(response["body"])["data"]["items"] == []


# ---------------------------------------------------------------------------
# Kind-aware target narrowing
# ---------------------------------------------------------------------------


def _flagged_for_row():
    """A tenant contract only a field constraint can express: both ends are ``person``.

    No SEEDED contract narrows by kind since ``portrays`` was retired (a character is
    its own type now); a tenant may still author one, so the picker must honour it.
    """
    return {
        "relationship_type_id": "flagged-for",
        "display_name": "Flagged for",
        "reverse_label": "flags",
        "source_types": ["person"],
        "target_types": ["person"],
        "cardinality": "many_to_many",
        "allow_circular": False,
        "endpoint_constraints": {
            "source": {"entity_type_id": "person", "fields": {"identityKind": ["human_person"]}},
            "target": {
                "entity_type_id": "person",
                "fields": {"identityKind": ["unknown_recurring_identity"]},
            },
        },
        "origin": "tenant",
        "status": "active",
        "source_schema_id": "sch-tenant-relationship-flagged-for",
    }


def _person(eid, name, identity_kind=None):
    item = _entity(eid, "person", name)
    if identity_kind is not None:
        item["identity_kind"] = identity_kind
    item["lifecycle_state"] = "active"
    return item


class TestLinkTargetKindConstraint:
    @pytest.fixture(autouse=True)
    def _browse(self):
        with patch("routes.list_entities.browse_entities") as browse:
            self.mock_browse = browse
            yield

    """``target_types`` alone narrows NOTHING for ``portrays``.

    Both endpoints are ``person``, so a types-only filter offers every person in
    the tenant and the link 422s on submit. The kind constraint is what makes the
    picker correct.
    """

    @patch("routes.list_entities._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_browse_mode_excludes_targets_of_the_wrong_kind(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_flagged_for_row()] if t == "tenant-1" else []
        )
        self.mock_browse.side_effect = _fake_browse(
            [
                _person("e-face-7", "Person 7", "unknown_recurring_identity"),
                _person("e-face-9", "Person 9", "unknown_recurring_identity"),
                _person("e-human", "A Reviewer", "human_person"),  # wrong kind
                _person("e-nokind", "No Kind"),  # kind never established
            ],
        )

        response = handler(_event({"relationshipType": "flagged-for"}), lambda_context)

        assert response["statusCode"] == 200
        items = json.loads(response["body"])["data"]["items"]
        assert {i["entityId"] for i in items} == {"e-face-7", "e-face-9"}

    @patch("routes.list_entities._repository")
    @patch("routes.list_entities.search_entities")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_search_mode_passes_the_allowed_kinds_to_the_gateway(
        self, mock_ctx, mock_link_repo, mock_search, mock_repo, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_flagged_for_row()] if t == "tenant-1" else []
        )
        mock_search.return_value = [_person("e-face-7", "Person 7", "unknown_recurring_identity")]
        # Hits flow through the thumbnail resolver, which reads the type catalog.
        mock_repo.list_entity_types.return_value = []

        response = handler(
            _event({"relationshipType": "flagged-for", "q": "person"}), lambda_context
        )

        assert response["statusCode"] == 200
        kwargs = mock_search.call_args.kwargs
        assert kwargs["entity_types"] == ["person"]
        assert kwargs["identity_kinds"] == ["unknown_recurring_identity"]

    @patch("routes.list_entities.search_entities")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_a_contract_with_no_target_constraint_passes_no_kind_filter(
        self, mock_ctx, mock_link_repo, mock_search, lambda_context
    ):
        # sameAs is kind-agnostic by design; a kind filter here would hide exactly
        # the candidates a merge needs.
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_link_repo.list_relationship_types.side_effect = lambda t: (
            [_reltype_row(["topic"])] if t == "tenant-1" else []
        )
        mock_search.return_value = []

        handler(_event({"relationshipType": "aboutTopic", "q": "x"}), lambda_context)

        assert mock_search.call_args.kwargs["identity_kinds"] is None

    @patch("routes.list_entities._repository")
    @patch("routes.relationship_linker._repository")
    @patch("routes.list_entities.get_current_context")
    def test_no_relationship_type_means_no_kind_filter(
        self, mock_ctx, mock_link_repo, mock_repo, lambda_context
    ):
        # A plain browse must not inherit any picker narrowing.
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        self.mock_browse.side_effect = _fake_browse(
            [_person("e-human", "An Actor", "human_person"), _person("e-nokind", "No Kind")],
        )

        response = handler(_event(), lambda_context)

        items = json.loads(response["body"])["data"]["items"]
        assert {i["entityId"] for i in items} == {"e-human", "e-nokind"}
        mock_link_repo.list_relationship_types.assert_not_called()
