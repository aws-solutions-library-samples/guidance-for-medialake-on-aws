"""Route-level tests for the identity write path.

Covers the four things that make the identity model trustworthy, each of which is
a rule the generic entity routes deliberately cannot express:

- ``POST /entities`` accepts ``identityKind`` (a description the caller knows) and
  REFUSES ``lifecycleState`` / ``verificationState`` / ``mergedInto`` (assertions
  about process only the service can make honestly).
- ``POST /entities`` with a ``mintKey`` converges on retry instead of duplicating.
- ``promote`` / ``verify`` / ``merge`` are the only writers of those fields, and
  ``human_confirmed`` is unreachable without a human.
- ``GET /entities/{id}?resolve=true`` follows a merge to the survivor, which is why
  merge keeps the loser's row.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

from tests._support.activity import committing
from tests._support.document_events import as_published


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture()
def unattended_permitted(monkeypatch):
    """Opt a test into an unattended-capable deployment (``faces.unattended_identities``).

    An opt-in fixture rather than an autouse default, deliberately: the flag
    defaults to OFF in every real deployment, so a test that exercises a
    ``policyRef`` path has to say so. Making it the ambient default would let a
    regression in the gate pass unnoticed in every one of those tests.
    """
    monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", "true")


def _event(method: str, path: str, *, body: dict | None = None, query: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _entity(entity_id="e-1", **overrides) -> dict:
    item = {
        "PK": f"TENANT#tenant-1#ENTITY#{entity_id}",
        "SK": "CORE",
        "tenant_id": "tenant-1",
        "entity_id": entity_id,
        "entity_type_id": "person",
        "name": "Jane Doe",
        "status": "active",
        "origin": "manual",
        "identity_kind": "human_person",
        "lifecycle_state": "active",
        "verification_state": "unverified",
    }
    item.update(overrides)
    return item


def _call(event):
    # Import ``api.handler`` (aliased by the conftest to the bare ``handler``) but
    # PATCH bare ``routes.X``. The asymmetry is the established convention here and
    # it is load-bearing in both directions: the route closures register against the
    # bare modules' resolver, so patching ``api.routes.X`` would patch a second
    # module object and every request would 404 — while importing bare ``handler``
    # resolves against whichever domain reached ``sys.path`` first, which breaks when
    # several domains' suites run in one process.
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    # Standard envelope: {"data": {...}, "meta": {...}}. Error responses are not
    # enveloped, so fall back to the raw body.
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


def _review_auth() -> dict:
    return {"authorization": {"reviewId": "rev-1"}}


def _policy_auth() -> dict:
    return {"authorization": {"policyRef": "faces/unattended@v1", "runId": "run-1"}}


# ---------------------------------------------------------------------------
# POST /entities — what a caller may and may not assert
# ---------------------------------------------------------------------------


class TestCreateWithIdentityFields:
    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_identity_kind_is_caller_settable(self, mock_ctx, mock_repo, _publish):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_repo.create.side_effect = committing(_publish, lambda item, **_: item)

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Jane Doe",
                    "identityKind": "human_person",
                },
            )
        )

        assert status == 201
        assert body["identityKind"] == "human_person"
        written = mock_repo.create.call_args.args[0]
        # Both derived, never taken from the body: a NAMED create is active, and
        # verification always starts at unverified.
        assert written["lifecycle_state"] == "active"
        assert written["verification_state"] == "unverified"

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_unknown_recurring_mint_is_a_draft(self, mock_ctx, mock_repo, _publish):
        """A recurring face nobody has identified yet: hidden from default browse,
        present and linkable.

        Draftness is read off the KIND, not off the label. A mint must send some
        name because the field is required, so ``Person 7`` is a placeholder rather
        than an identification — and deciding on the string would make it depend on
        whether the placeholder happened to be blank.
        """
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_repo.create.side_effect = committing(_publish, lambda item, **_: item)

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Person 7",
                    "identityKind": "unknown_recurring_identity",
                },
            )
        )

        assert status == 201
        assert body["lifecycleState"] == "draft"

    @patch("routes.create_entity.get_current_context")
    def test_unknown_identity_kind_is_rejected(self, mock_ctx):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        status, _ = _call(
            _event(
                "POST",
                "/entities",
                body={"entityTypeId": "person", "name": "X", "identityKind": "persona"},
            )
        )
        assert status == 400

    @pytest.mark.parametrize(
        "field,value",
        [
            ("lifecycleState", "active"),
            ("verificationState", "human_confirmed"),
            ("mergedInto", "e-other"),
        ],
    )
    @patch("routes.create_entity.get_current_context")
    def test_process_assertions_are_refused(self, mock_ctx, field, value):
        """Accepting ``verificationState: human_confirmed`` on a create — from any
        principal — would reproduce the audit hole the transition routes exist to
        close, on the one route every caller already has."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        status, _ = _call(
            _event(
                "POST",
                "/entities",
                body={"entityTypeId": "person", "name": "X", field: value},
            )
        )
        assert status in (400, 422)

    @patch("routes.create_entity.get_current_context")
    def test_unknown_property_is_rejected_not_dropped(self, mock_ctx):
        """``extra="forbid"``. It was ``ignore``, so a caller could send a field and
        get a 201 describing an entity that never had it."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        status, _ = _call(
            _event(
                "POST",
                "/entities",
                body={"entityTypeId": "person", "name": "X", "notAField": 1},
            )
        )
        assert status in (400, 422)

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_origin_follows_the_principal(self, mock_ctx, mock_repo, _publish):
        """It was hardcoded ``manual``, so a pipeline-minted identity claimed a
        human had entered it — and ``origin`` is the field an auditor reads to ask
        exactly that."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_repo.create.side_effect = committing(_publish, lambda item, **_: item)

        _call(_event("POST", "/entities", body={"entityTypeId": "person", "name": "X"}))

        assert mock_repo.create.call_args.args[0]["origin"] == "system"


class TestIdempotentMint:
    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_same_mint_key_derives_the_same_id(self, mock_ctx, mock_repo, _publish):
        """The id is DERIVED from the key because the entities table has no GSI to
        look one up by — which is what makes the conditional write self-sufficient."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_repo.create.side_effect = committing(_publish, lambda item, **_: item)

        ids = []
        for _ in range(2):
            _, body = _call(
                _event(
                    "POST",
                    "/entities",
                    body={
                        "entityTypeId": "person",
                        "name": "Person 7",
                        "identityKind": "unknown_recurring_identity",
                        "mintKey": "asset-1:run-1:cluster-7",
                    },
                )
            )
            ids.append(body["entityId"])

        assert ids[0] == ids[1]

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_retry_converges_on_the_existing_entity(self, mock_ctx, mock_repo, mock_publish):
        """A ``face-resolve`` chunk that died after minting 12 of 20 identities WILL
        be retried. Without this it mints 12 duplicates."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        # Conditional write lost the race.
        mock_repo.create.side_effect = committing(mock_publish, lambda *_a, **_k: None)
        mock_repo.get.return_value = _entity("e-existing")

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Person 7",
                    "mintKey": "asset-1:run-1:cluster-7",
                },
            )
        )

        assert status == 200
        assert body["entityId"] == "e-existing"
        # No second EntityCreated — the entity already exists, and re-announcing it
        # would re-run every projection and re-arm the merge proposer.
        mock_publish.assert_not_called()

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_converging_on_a_merged_entity_returns_its_survivor(
        self, mock_ctx, mock_repo, mock_publish
    ):
        """An identity key keeps deriving a merged entity's id. Returning that id would
        link every later run's evidence to an entity a human already merged away."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_repo.create.side_effect = committing(mock_publish, lambda *_a, **_k: None)
        merged = _entity("e-merged", lifecycle_state="merged", merged_into="e-survivor")
        survivor = _entity("e-survivor", name="Gareth Pryce")
        # The derived id reads the merged row; the survivor id reads the survivor.
        mock_repo.get.side_effect = lambda _t, entity_id, **_k: (
            survivor if entity_id == "e-survivor" else merged
        )
        mock_repo.resolve_survivor.return_value = "e-survivor"

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "person",
                    "name": "Gareth Pryce",
                    "mintKey": "identity:v1:person:name:jerold powers",
                },
            )
        )

        assert status == 200
        assert body["entityId"] == "e-survivor"
        derived_id = mock_repo.get.call_args_list[0].args[1]
        assert body["resolvedFrom"] == derived_id
        mock_repo.resolve_survivor.assert_called_once_with("tenant-1", derived_id)
        mock_publish.assert_not_called()

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_converging_on_a_live_entity_has_no_resolved_from(
        self, mock_ctx, mock_repo, mock_publish
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_repo.create.side_effect = committing(mock_publish, lambda *_a, **_k: None)
        mock_repo.get.return_value = _entity("e-existing")

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={"entityTypeId": "person", "name": "X", "mintKey": "k-1"},
            )
        )

        assert status == 200
        assert body["entityId"] == "e-existing"
        assert body.get("resolvedFrom") is None
        mock_repo.resolve_survivor.assert_not_called()

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_a_broken_redirect_returns_the_merged_entity_not_an_error(
        self, mock_ctx, mock_repo, mock_publish
    ):
        """A chain that cannot be followed (survivor purged) must not fail the create;
        the caller sees the merged entity and its lifecycle state."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_repo.create.side_effect = committing(mock_publish, lambda *_a, **_k: None)
        merged = _entity("e-merged", lifecycle_state="merged", merged_into="e-gone")
        # The first read is the derived id (the merged row); the survivor read misses.
        mock_repo.get.side_effect = [merged, None]
        mock_repo.resolve_survivor.return_value = "e-gone"

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={"entityTypeId": "person", "name": "X", "mintKey": "k-2"},
            )
        )

        assert status == 200
        assert body["entityId"] == "e-merged"
        assert body["lifecycleState"] == "merged"
        assert body.get("resolvedFrom") is None

    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_unkeyed_collision_is_an_error_not_convergence(self, mock_ctx, mock_repo):
        """A uuid4 collision is not idempotency; it is a bug worth surfacing."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_repo.create.return_value = None

        status, _ = _call(_event("POST", "/entities", body={"entityTypeId": "person", "name": "X"}))
        assert status == 400


# ---------------------------------------------------------------------------
# The transition routes
# ---------------------------------------------------------------------------


class TestPromote:
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_promotes_kind_and_records_the_evidence(self, mock_ctx, mock_repo, _publish):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(identity_kind="unknown_recurring_identity")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )
        # A kind change now re-validates the entity's existing edges against their
        # contracts' kind constraints, so the route reads the link set.
        mock_repo.list_relationships.return_value = []

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "human_person", **_review_auth()},
            )
        )

        assert status == 200
        assert body["identityKind"] == "human_person"
        # The transition's evidence rides the Activity row, not a list on CORE.
        assert "identity_audit" not in mock_repo.update.call_args.args[2]
        entry = mock_repo.update.call_args.kwargs["details"]
        assert entry["kind"] == "promote"
        assert entry["review_id"] == "rev-1"
        assert entry["by_human"] is True

    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_unattended_promotion_records_the_policy(
        self, mock_ctx, mock_repo, _publish, unattended_permitted
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service", is_service=True
        )
        mock_repo.get.return_value = _entity(identity_kind="unknown_recurring_identity")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )
        mock_repo.list_relationships.return_value = []

        status, _ = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "human_person", **_policy_auth()},
            )
        )

        assert status == 200
        entry = mock_repo.update.call_args.kwargs["details"]
        assert entry["policy_ref"] == "faces/unattended@v1"
        assert entry["run_id"] == "run-1"
        assert entry["by_human"] is False

    @patch("routes.identity_transitions.get_current_context")
    def test_authorization_is_required(self, mock_ctx):
        """Neither form of evidence is optional: the whole value of the field is
        telling a human decision from a machine one afterwards."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        status, _ = _call(
            _event("POST", "/entities/e-1/promote", body={"identityKind": "human_person"})
        )
        assert status in (400, 422)

    @patch("routes.identity_transitions.get_current_context")
    def test_both_forms_of_authorization_is_a_contradiction(self, mock_ctx):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        status, _ = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={
                    "identityKind": "human_person",
                    "authorization": {
                        "reviewId": "rev-1",
                        "policyRef": "p",
                        "runId": "r",
                    },
                },
            )
        )
        assert status in (400, 422)

    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_merged_entity_cannot_be_promoted(self, mock_ctx, mock_repo):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(lifecycle_state="merged", merged_into="e-2")

        status, _ = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "human_person", **_review_auth()},
            )
        )
        assert status == 422


class TestPromoteReValidatesExistingRelationships:
    """A kind transition must not leave edges the contract no longer permits.

    A contract may narrow an endpoint by identity kind, and endpoint enforcement runs
    at LINK time — so without this check, re-kinding an endpoint would silently leave
    an invalid edge and nothing would ever notice.

    No SEEDED contract narrows by kind any more: ``portrays`` was the only one, and it
    went when ``character`` became a type of its own.
    The mechanism is generic and a tenant may still author such a contract, so it is
    exercised here with one: an identified human flags a recurring face nobody has
    named yet, so the source must be ``human_person`` and the target
    ``unknown_recurring_identity``.
    """

    FLAGGED_FOR_ROW = {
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

    @staticmethod
    def _edge(rel_id="rel-1", source_id="e-1", target_id="e-2") -> dict:
        return {
            "relationship_id": rel_id,
            "relationship_type": "flagged-for",
            "source_id": source_id,
            "target_id": target_id,
        }

    @patch("routes.relationship_linker._repository")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_demoting_a_constrained_source_is_refused_with_the_offending_ids(
        self, mock_ctx, mock_repo, _publish, mock_linker_repo
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(identity_kind="human_person")
        mock_repo.list_relationships.return_value = [self._edge()]
        mock_linker_repo.list_relationship_types.return_value = [self.FLAGGED_FOR_ROW]

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "unknown_recurring_identity", **_review_auth()},
            )
        )

        assert status == 422
        message = json.dumps(body)
        assert "rel-1" in message
        # Refuses rather than cascading a delete: an edge somebody curated is not
        # this route's to discard, and the two remedies are a human's choice.
        mock_repo.update.assert_not_called()

    @patch("routes.relationship_linker._repository")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_a_compatible_reclassification_still_lands(
        self, mock_ctx, mock_repo, _publish, mock_linker_repo
    ):
        # The entity is the TARGET of an edge whose target constraint admits both
        # kinds, so naming the face must not be blocked.
        permissive = {
            **self.FLAGGED_FOR_ROW,
            "endpoint_constraints": {
                **self.FLAGGED_FOR_ROW["endpoint_constraints"],
                "target": {
                    "entity_type_id": "person",
                    "fields": {"identityKind": ["unknown_recurring_identity", "human_person"]},
                },
            },
        }
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(identity_kind="unknown_recurring_identity")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )
        mock_repo.list_relationships.return_value = [
            self._edge(source_id="e-reviewer", target_id="e-1")
        ]
        mock_linker_repo.list_relationship_types.return_value = [permissive]

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "human_person", **_review_auth()},
            )
        )

        assert status == 200
        assert body["identityKind"] == "human_person"

    @patch("routes.relationship_linker._repository")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_naming_a_constrained_target_breaks_its_incoming_edge(
        self, mock_ctx, mock_repo, _publish, mock_linker_repo
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(identity_kind="unknown_recurring_identity")
        mock_repo.list_relationships.return_value = [
            self._edge(source_id="e-reviewer", target_id="e-1")
        ]
        mock_linker_repo.list_relationship_types.return_value = [self.FLAGGED_FOR_ROW]

        status, _ = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "human_person", **_review_auth()},
            )
        )
        assert status == 422

    @patch("routes.relationship_linker._repository")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_an_unchanged_kind_never_reads_the_relationship_set(
        self, mock_ctx, mock_repo, _publish, mock_linker_repo
    ):
        # A lifecycle-only move cannot break a kind constraint, and the scan is
        # not free.
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(identity_kind="human_person")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )

        status, _ = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "human_person", **_review_auth()},
            )
        )

        assert status == 200
        mock_repo.list_relationships.assert_not_called()
        mock_linker_repo.list_relationship_types.assert_not_called()


class TestNarrativeEntitiesAreRefusedByTheTransitionRoutes:
    """A character or a story place is not an identity.

    Promote, verify and merge are decisions about who a REAL face belongs to; on a
    role in a script they would mint an identity history for something no camera ever
    saw. Refused by TYPE, with a typed error naming the remedy, before anything is read
    beyond the row itself or written.
    """

    @staticmethod
    def _character(entity_id="e-1") -> dict:
        item = _entity(entity_id, entity_type_id="character", name="Example Role")
        for key in ("identity_kind", "lifecycle_state", "verification_state"):
            item.pop(key, None)
        return item

    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_promote_refuses_a_character(self, mock_ctx, mock_repo, mock_publish):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = self._character()

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/promote",
                body={"identityKind": "human_person", **_review_auth()},
            )
        )

        assert status == 422
        assert "ENT_NOT_AN_IDENTITY" in json.dumps(body)
        mock_repo.update.assert_not_called()
        mock_repo.list_relationships.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_verify_refuses_a_story_place(self, mock_ctx, mock_repo, mock_publish):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = {
            **self._character(),
            "entity_type_id": "narrative-location",
        }

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/verify",
                body={"verificationState": "human_confirmed", **_review_auth()},
            )
        )

        assert status == 422
        assert "ENT_NOT_AN_IDENTITY" in json.dumps(body)
        mock_repo.update.assert_not_called()
        mock_publish.assert_not_called()

    @pytest.mark.parametrize("narrative_end", ["loser", "survivor"])
    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_merge_refuses_a_character_at_either_end(
        self, mock_ctx, mock_repo, mock_publish, mock_identity, narrative_end
    ):
        """Both ends, because a merge INTO a character would hand a real person's
        faces and audit trail to a role just as surely as merging the role away."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.return_value = None
        narrative_id = "e-1" if narrative_end == "loser" else "e-2"
        mock_repo.get.side_effect = lambda _t, eid: (
            self._character(eid) if eid == narrative_id else _entity(eid)
        )

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/merge",
                body={"mergedInto": "e-2", **_review_auth()},
            )
        )

        assert status == 422, body
        assert "ENT_NOT_AN_IDENTITY" in json.dumps(body)
        assert narrative_id in json.dumps(body)
        mock_repo.merge_into.assert_not_called()
        mock_repo.update.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_create_refuses_an_identity_kind_on_a_character(self, mock_ctx, mock_repo, _publish):
        """The create route is the fourth way to give an entity an identity history:
        an ``identityKind`` on the body starts the lifecycle and verification states."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_repo.create.side_effect = lambda item, **_: item

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={
                    "entityTypeId": "character",
                    "name": "Example Role",
                    "identityKind": "human_person",
                },
            )
        )

        assert status == 422
        assert "ENT_NOT_AN_IDENTITY" in json.dumps(body)
        mock_repo.create.assert_not_called()

    @patch("routes.create_entity.publish_event", create=True)
    @patch("routes.create_entity._repository")
    @patch("routes.create_entity.get_current_context")
    def test_a_character_without_an_identity_kind_is_created_normally(
        self, mock_ctx, mock_repo, _publish
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_repo.create.side_effect = lambda item, **_: item

        status, body = _call(
            _event(
                "POST",
                "/entities",
                body={"entityTypeId": "character", "name": "Example Role"},
            )
        )

        assert status == 201
        written = mock_repo.create.call_args.args[0]
        assert "identity_kind" not in written
        assert "lifecycle_state" not in written
        assert "verification_state" not in written


class TestVerify:
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_human_can_confirm(self, mock_ctx, mock_repo, _publish):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(verification_state="machine_named")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/verify",
                body={"verificationState": "human_confirmed", **_review_auth()},
            )
        )

        assert status == 200
        assert body["verificationState"] == "human_confirmed"

    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_policy_cannot_reach_human_confirmed(self, mock_ctx, mock_repo, unattended_permitted):
        """The invariant that holds in every review mode. Enforced on the EVIDENCE,
        not on the caller's identity or capabilities — a service principal holding
        ``entities:transition`` still cannot do this.

        Run with unattended identities PERMITTED on purpose: the point is that this
        refusal does not depend on the deployment flag. Even where a machine may
        name people, it may not claim a human confirmed it."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service", is_service=True
        )
        mock_repo.get.return_value = _entity(verification_state="machine_named")

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/verify",
                body={"verificationState": "human_confirmed", **_policy_auth()},
            )
        )

        assert status == 422
        assert "human" in json.dumps(body).lower()

    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_policy_can_reach_machine_named(
        self, mock_ctx, mock_repo, _publish, unattended_permitted
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service", is_service=True
        )
        mock_repo.get.return_value = _entity(verification_state="unverified")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/verify",
                body={"verificationState": "machine_named", **_policy_auth()},
            )
        )

        assert status == 200
        assert body["verificationState"] == "machine_named"


class TestMerge:
    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_merge_into_a_concurrently_merged_survivor_is_409_and_emits_nothing(
        self, mock_ctx, mock_repo, mock_publish, mock_identity
    ):
        """A→B and B→A both read a live target; the write must be the arbiter.
        The loser of the race gets 409 and no EntityMerged — no tombstone 2-cycle."""
        from infra.repositories import MergeTargetMergedError

        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.return_value = None
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)  # both still read live
        mock_repo.merge_into.side_effect = MergeTargetMergedError("e-2")

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/merge",
                body={"mergedInto": "e-2", **_review_auth()},
            )
        )

        assert status == 409, body
        assert "e-2" in body["error"]["message"]
        assert not any(
            call.args[0].detail_type == "EntityMerged" for call in mock_publish.call_args_list
        )
        # The merge write goes through the survivor-conditioned path, never the
        # plain update.
        mock_repo.merge_into.assert_called_once()
        mock_repo.update.assert_not_called()

    @pytest.mark.parametrize(
        ("survivor_status", "loser_status", "blamed"),
        [("purging", "active", "e-2"), ("active", "purging", "e-1")],
    )
    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_merge_refuses_a_purging_survivor_or_loser(
        self, mock_ctx, mock_repo, mock_identity, survivor_status, loser_status, blamed
    ):
        """The survivor must be active and not purging; the loser active."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.return_value = None
        statuses = {"e-1": loser_status, "e-2": survivor_status}
        mock_repo.get.side_effect = lambda t, eid: _entity(eid, status=statuses[eid])

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/merge",
                body={"mergedInto": "e-2", **_review_auth()},
            )
        )

        assert status == 409, body
        assert body["error"]["code"] == "ENTITY_PURGING"
        assert blamed in body["error"]["message"]
        mock_repo.merge_into.assert_not_called()

    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_merge_keeps_the_row_and_emits_once(
        self, mock_ctx, mock_repo, mock_publish, mock_identity
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.return_value = None
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)
        mock_repo.update.side_effect = committing(
            mock_publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )
        mock_repo.merge_into.side_effect = committing(
            mock_publish, lambda t, e, s, updates, **_: {**_entity(), **updates}
        )

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/merge",
                body={"mergedInto": "e-2", **_review_auth()},
            )
        )

        assert status == 200
        assert body["lifecycleState"] == "merged"
        assert body["mergedInto"] == "e-2"

        # EntityUpdated (reindex) + EntityMerged (rewire). The merge event is
        # emitted only AFTER the write lands, and only from here — the async
        # resolver proposes and never emits.
        detail_types = [call.args[0].detail_type for call in mock_publish.call_args_list]
        assert detail_types.count("EntityMerged") == 1
        merged_event = next(
            call.args[0]
            for call in mock_publish.call_args_list
            if call.args[0].detail_type == "EntityMerged"
        )
        assert merged_event.canonical_entity_id == "e-2"
        assert merged_event.merged_entity_id == "e-1"
        # The producer matches contracts/events/entity-merged.schema.json.
        as_published(merged_event, tenant_id=merged_event.tenant_id)

    # The merge and its voice follow-up moved into infra.identity_merge (shared with the
    # name-variant proposal apply), so the voice registry is patched where it is called.
    @patch("infra.identity_merge.voice_lifecycle")
    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_merge_moves_the_losers_voice_evidence_to_the_survivor(
        self, mock_ctx, mock_repo, _publish, mock_identity, mock_voice
    ):
        """voice evidence follows the surviving identity,
        and a failure there never fails the merge the human confirmed."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.return_value = None
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)
        mock_repo.merge_into.side_effect = lambda t, e, s, updates, **_: {**_entity(), **updates}
        mock_voice.repoint_on_merge.side_effect = RuntimeError("throttled")

        status, _ = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_review_auth()})
        )

        assert status == 200
        mock_voice.repoint_on_merge.assert_called_once_with(mock_identity, "tenant-1", "e-1", "e-2")

    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_identities_in_different_face_indexes_cannot_merge(
        self, mock_ctx, mock_repo, mock_publish, mock_identity
    ):
        """A person's vectors live in exactly one index.
        Merging across indexes would leave the survivor with faces the erasure walk
        (which follows the profile) could not find."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.side_effect = lambda _t, eid: {
            "e-1": {"collection_id": "mlake-dev-t-tenant-1-a1a1a1a1-archive"},
            "e-2": {"collection_id": "mlake-dev-t-tenant-1-a1a1a1a1"},
        }[eid]
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)

        status, body = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_review_auth()})
        )

        assert status == 422
        assert "FACE_INDEX_MISMATCH" in json.dumps(body)
        mock_repo.update.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_an_unenrolled_identity_can_merge_into_an_enrolled_one(
        self, mock_ctx, mock_repo, mock_publish, mock_identity
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.side_effect = lambda _t, eid: (
            {"collection_id": "mlake-dev-t-tenant-1-a1a1a1a1"} if eid == "e-2" else None
        )
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)
        mock_repo.update.side_effect = committing(
            mock_publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )
        mock_repo.merge_into.side_effect = committing(
            mock_publish, lambda t, e, s, updates, **_: {**_entity(), **updates}
        )

        status, _ = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_review_auth()})
        )
        assert status == 200

    @patch("routes.identity_transitions.get_current_context")
    def test_service_principal_cannot_merge(self, mock_ctx, unattended_permitted):
        """A pipeline may classify an identity it minted; collapsing two identities
        a human curated is not a machine decision.

        Unattended identities are PERMITTED here so the 403 is attributable to the
        service-principal rule. With the flag off the request would also be refused,
        by the ``policyRef`` gate, and the test would pass for the wrong reason."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service", is_service=True
        )
        status, _ = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_policy_auth()})
        )
        assert status == 403

    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_cannot_merge_into_self(self, mock_ctx, mock_repo):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)
        status, _ = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-1", **_review_auth()})
        )
        assert status == 400

    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_cannot_merge_into_an_already_merged_entity(self, mock_ctx, mock_repo):
        """That would build a chain whose head moves later; point at the survivor
        the caller actually means."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.side_effect = lambda t, eid: (
            _entity(eid)
            if eid == "e-1"
            else _entity(eid, lifecycle_state="merged", merged_into="e-3")
        )
        status, _ = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_review_auth()})
        )
        assert status == 422


# ---------------------------------------------------------------------------
# Merge redirection — why keeping the row is worth it
# ---------------------------------------------------------------------------


class TestArchive:
    """``POST /entities/{id}/archive`` — the only writer of ``archived``.

    A pipeline may call it (it classifies an identity, it collapses nothing), which is
    what lets a live-hour pipeline retire an interview a later window retracted.
    """

    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_a_pipeline_can_archive_and_the_audit_records_why(
        self, mock_ctx, mock_repo, mock_publish, unattended_permitted
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service", is_service=True
        )
        mock_repo.get.return_value = _entity(entity_type_id="interview", identity_kind=None)
        mock_repo.update.side_effect = lambda t, e, updates, **_: {**_entity(), **updates}

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/archive",
                body={"reason": "retracted by a later window", **_policy_auth()},
            )
        )

        assert status == 200
        assert body["lifecycleState"] == "archived"
        mock_repo.update.assert_called_once()
        assert mock_repo.update.call_args.args[2] == {"lifecycle_state": "archived"}
        # The audit entry is the Activity row's details, committed with the write, and
        # EntityUpdated is committed with it too (published by the relay, not the route).
        details = mock_repo.update.call_args.kwargs["details"]
        assert details["kind"] == "archive"
        assert details["reason"] == "retracted by a later window"
        assert mock_repo.update.call_args.kwargs["event_for"] is not None
        mock_publish.assert_not_called()

    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_re_archiving_converges_without_a_write(self, mock_ctx, mock_repo, mock_publish):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(lifecycle_state="archived")

        status, _ = _call(_event("POST", "/entities/e-1/archive", body=_review_auth()))

        assert status == 200
        mock_repo.update.assert_not_called()
        mock_publish.assert_not_called()

    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_a_merged_entity_cannot_be_archived(self, mock_ctx, mock_repo):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(lifecycle_state="merged", merged_into="e-2")

        status, _ = _call(_event("POST", "/entities/e-1/archive", body=_review_auth()))

        assert status == 422


class TestResolveMergedEntity:
    @patch("routes.get_entity._repository")
    @patch("routes.get_entity.get_current_context")
    def test_merged_entity_returns_itself_by_default(self, mock_ctx, mock_repo):
        """Carrying ``mergedInto`` so the caller can see what happened and decide."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_repo.get.return_value = _entity("e-1", lifecycle_state="merged", merged_into="e-2")

        status, body = _call(_event("GET", "/entities/e-1"))

        assert status == 200
        assert body["entityId"] == "e-1"
        assert body["mergedInto"] == "e-2"

    @patch("routes.get_entity._repository")
    @patch("routes.get_entity.get_current_context")
    def test_resolve_follows_the_chain(self, mock_ctx, mock_repo):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        rows = {
            "e-1": _entity("e-1", lifecycle_state="merged", merged_into="e-2"),
            "e-2": _entity("e-2", lifecycle_state="merged", merged_into="e-3"),
            "e-3": _entity("e-3"),
        }
        mock_repo.get.side_effect = lambda t, eid: rows.get(eid)

        status, body = _call(_event("GET", "/entities/e-1", query={"resolve": "true"}))

        assert status == 200
        assert body["entityId"] == "e-3"

    @patch("routes.get_entity._repository")
    @patch("routes.get_entity.get_current_context")
    def test_resolution_does_not_loop_forever(self, mock_ctx, mock_repo):
        """The merge route refuses to build a cycle, but a read path cannot rely on
        "should not" — an unbounded follow is a request that hangs."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        rows = {
            "e-1": _entity("e-1", lifecycle_state="merged", merged_into="e-2"),
            "e-2": _entity("e-2", lifecycle_state="merged", merged_into="e-1"),
        }
        mock_repo.get.side_effect = lambda t, eid: rows.get(eid)

        status, body = _call(_event("GET", "/entities/e-1", query={"resolve": "true"}))

        assert status == 200
        assert body["entityId"] in {"e-1", "e-2"}

    @patch("routes.get_entity._repository")
    @patch("routes.get_entity.get_current_context")
    def test_broken_link_returns_the_last_resolvable_row(self, mock_ctx, mock_repo):
        """The survivor was erased. "Merged into something since erased" is better
        answered with the merged row than with a 404."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        rows = {"e-1": _entity("e-1", lifecycle_state="merged", merged_into="e-gone")}
        mock_repo.get.side_effect = lambda t, eid: rows.get(eid)

        status, body = _call(_event("GET", "/entities/e-1", query={"resolve": "true"}))

        assert status == 200
        assert body["entityId"] == "e-1"


# ---------------------------------------------------------------------------
# PATCH must not be a back door
# ---------------------------------------------------------------------------


class TestPatchRefusesIdentityFields:
    @pytest.mark.parametrize(
        "field,value",
        [
            ("identityKind", "human_person"),
            ("lifecycleState", "active"),
            ("verificationState", "human_confirmed"),
            ("mergedInto", "e-2"),
        ],
    )
    @patch("routes.update_entity.get_current_context")
    def test_identity_fields_are_refused(self, mock_ctx, field, value):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, _ = _call(_event("PATCH", "/entities/e-1", body={field: value}))
        assert status in (400, 422)

    @patch("routes.update_entity._repository")
    @patch("routes.update_entity.get_current_context")
    def test_loose_metadata_is_refused_and_nothing_is_written(self, mock_ctx, mock_repo):
        """
        route straight to the row — no schema validation, no editability floor,
        no grant, no version. The governed ``PATCH /entities/{id}/metadata`` is
        the one writer; this route names it and writes nothing."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        body = {"metadata": {"sch-system-entity-location": {"coordinates": "48.8, 2.3"}}}
        status, payload = _call(_event("PATCH", "/entities/e-1", body=body))
        assert status in (400, 422)
        assert "PATCH /entities/{id}/metadata" in json.dumps(payload)
        mock_repo.update.assert_not_called()


# ---------------------------------------------------------------------------
# faces.unattended_identities — the deployment gate on policyRef evidence
# ---------------------------------------------------------------------------


class TestUnattendedIdentitiesGate:
    """``faces.unattended_identities: false`` refuses a ``policyRef`` transition.

    The capability catalog cannot express this: a pipeline principal legitimately
    holds ``entities:transition`` in EVERY deployment, because it still classifies
    identities a review authorized. What the flag changes is whether an unattended
    *decision* is acceptable evidence — a property of the deployment, not the
    caller. Which is why the check is on the authorization form, not on
    ``is_service``.
    """

    @staticmethod
    def _svc_ctx():
        return MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service", is_service=True
        )

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/entities/e-1/promote", {"identityKind": "human_person"}),
            ("/entities/e-1/verify", {"verificationState": "machine_named"}),
        ],
    )
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_policy_ref_is_refused_by_default(self, mock_ctx, mock_repo, path, body):
        # No fixture: the DEFAULT posture. An unset env var must read as
        # review-gated, so a Lambda that missed the wiring withholds unattended
        # naming rather than granting it.
        mock_ctx.return_value = self._svc_ctx()
        mock_repo.get.return_value = _entity(identity_kind="unknown_recurring_identity")

        status, response = _call(_event("POST", path, body={**body, **_policy_auth()}))

        assert status == 403
        assert "unattended_identities" in json.dumps(response)
        # Refused BEFORE any write — the gate runs on the parsed body, not after
        # the state machine has been consulted.
        mock_repo.update.assert_not_called()

    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_merge_by_policy_is_refused_by_default(self, mock_ctx, mock_repo):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)

        status, _ = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_policy_auth()})
        )
        assert status == 403

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/entities/e-1/promote", {"identityKind": "human_person"}),
            ("/entities/e-1/verify", {"verificationState": "machine_named"}),
        ],
    )
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_review_authorized_transitions_are_unaffected_by_the_flag(
        self, mock_ctx, mock_repo, _publish, path, body
    ):
        # The flag gates unattended decisions only. A human decision must work in
        # the review-gated posture — that IS the review-gated posture.
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_repo.get.return_value = _entity(identity_kind="unknown_recurring_identity")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )
        mock_repo.list_relationships.return_value = []

        status, _ = _call(_event("POST", path, body={**body, **_review_auth()}))
        assert status == 200

    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_policy_ref_is_allowed_when_the_deployment_permits_it(
        self, mock_ctx, mock_repo, _publish, unattended_permitted
    ):
        mock_ctx.return_value = self._svc_ctx()
        mock_repo.get.return_value = _entity(verification_state="unverified")
        mock_repo.update.side_effect = committing(
            _publish, lambda t, e, updates, **_: {**_entity(), **updates}
        )

        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/verify",
                body={"verificationState": "machine_named", **_policy_auth()},
            )
        )
        assert status == 200
        assert body["verificationState"] == "machine_named"

    @pytest.mark.parametrize("raw", ["false", "False", "0", "yes", "on", "1", "TRUE ", ""])
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_only_the_literal_true_opens_the_gate(self, mock_ctx, mock_repo, raw, monkeypatch):
        # A narrow vocabulary means a typo reads as OFF. "1"/"yes"/"on" being
        # refused is the intended behaviour, not an oversight: the writer side
        # emits exactly "true"/"false", so anything else is a hand-edit or a bug.
        # "TRUE " with trailing space IS accepted — case and whitespace are
        # tolerated because those are transport accidents, not typos.
        monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", raw)
        mock_ctx.return_value = self._svc_ctx()
        mock_repo.get.return_value = _entity(verification_state="unverified")
        mock_repo.update.side_effect = lambda t, e, updates, **_: {**_entity(), **updates}

        status, _ = _call(
            _event(
                "POST",
                "/entities/e-1/verify",
                body={"verificationState": "machine_named", **_policy_auth()},
            )
        )
        assert status == (200 if raw.strip().lower() == "true" else 403)


@pytest.fixture(autouse=True)
def _resolution_rows():
    """The merge route moves resolution rows through a real repository; these tests mock
    the entity repository instead, so the move is stubbed here and tested against moto
    in ``test_person_resolve_routes``."""
    with patch("routes.identity_transitions._resolution_rows") as rows:
        rows.move_to_survivor.return_value = 0
        yield rows


class TestMergeMovesResolutionRows:
    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_a_merge_moves_the_rows_and_a_retry_moves_them_again(
        self, mock_ctx, mock_repo, mock_publish, mock_identity, _resolution_rows
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
        )
        mock_identity.get_face_profile.return_value = None
        mock_repo.get.side_effect = lambda t, eid: _entity(eid, entity_type_id="person")
        mock_repo.merge_into.side_effect = committing(
            mock_publish, lambda t, e, s, updates, **_: {**_entity(), **updates}
        )
        body = {"mergedInto": "e-2", **_review_auth()}
        status, _ = _call(_event("POST", "/entities/e-1/merge", body=body))
        assert status == 200
        _resolution_rows.move_to_survivor.assert_called_once_with(
            "tenant-1", "person", loser="e-1", survivor="e-2"
        )
        # The merge is applied; the retry still runs the move (it may have failed).
        mock_repo.get.side_effect = lambda t, eid: (
            _entity(eid, entity_type_id="person", lifecycle_state="merged", merged_into="e-2")
            if eid == "e-1"
            else _entity(eid, entity_type_id="person")
        )
        status, _ = _call(_event("POST", "/entities/e-1/merge", body=body))
        assert status == 200
        assert _resolution_rows.move_to_survivor.call_count == 2


class TestReviewServiceMerges:
    """The Review Service applies a reviewer's merge_into."""

    def _svc(self):
        return MagicMock(
            tenant_id="tenant-1",
            user_id="reviews-service",
            principal_type="service",
            principal_id="reviews-service",
            is_service=True,
        )

    @patch("routes.identity_transitions._identity")
    @patch("routes.identity_transitions.publish_event", create=True)
    @patch("routes.identity_transitions._repository")
    @patch("routes.identity_transitions.get_current_context")
    def test_it_may_merge_with_a_review_id(
        self, mock_ctx, mock_repo, mock_publish, mock_identity, _resolution_rows
    ):
        mock_ctx.return_value = self._svc()
        mock_identity.get_face_profile.return_value = None
        mock_repo.get.side_effect = lambda t, eid: _entity(eid)
        mock_repo.merge_into.side_effect = committing(
            mock_publish, lambda t, e, s, updates, **_: {**_entity(), **updates}
        )
        status, body = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_review_auth()})
        )
        assert status == 200 and body["mergedInto"] == "e-2"

    @patch("routes.identity_transitions.get_current_context")
    def test_it_may_not_merge_on_a_policy(self, mock_ctx, unattended_permitted):
        mock_ctx.return_value = self._svc()
        status, _ = _call(
            _event("POST", "/entities/e-1/merge", body={"mergedInto": "e-2", **_policy_auth()})
        )
        assert status == 403

    @pytest.mark.parametrize("action", ["promote", "verify"])
    @patch("routes.identity_transitions.get_current_context")
    def test_it_may_not_classify(self, mock_ctx, action):
        mock_ctx.return_value = self._svc()
        status, _ = _call(_event("POST", f"/entities/e-1/{action}", body=_review_auth()))
        assert status == 403
