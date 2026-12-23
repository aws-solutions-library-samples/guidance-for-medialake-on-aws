"""The guided-creation wizard's six routes, over the REAL Lambda entry.

Drives the actual resolver over moto with the Templates gateway and the models seam stubbed,
because what these routes claim is about COMPOSITION and ORDER OF OPERATIONS, not about HTTP:

* the plan is computed from the SERVER's rules and the client's ANSWERS, never from a
  document the client composed — so a draft can only ever be the draft the review step
  showed;
* the create runs the same semantic gate as every other write, and a wizard draft is not
  trusted for being ours;
* the create stamps ``generation_provenance: wizard`` and the draft KEEPS it across an
  editor save (the regression that made every wizard draft read "tenant-authored");
* the recommendation and the CHOSEN base are separate on the wire, so an author's own
  override is never presented as the engine's conclusion;
* an excluded section id the plan does not contain is refused, not ignored;
* the wizard row is occ-protected, is consumed by a successful create, and its DELETE
  needs only ``create`` — abandoning a wizard is not a lifecycle-destructive act;
* the archetype seam failing is a 503 that names what it tried, not a half-plan;
* **generate** validates the model's output with the SAME gate at PUBLISH
  strictness, repairs exactly once, and every branch ends in a 201 with a draft — with the
  outcome saying which branch ran, and the model never choosing the type or the partition.

"""

from __future__ import annotations

import json
from typing import Any

import boto3
import pytest
from domain.view_definitions import INITIAL_REVISION
from infra.repositories import SYSTEM_TENANT_ID
from moto import mock_aws

VIEWS_TABLE = "test-entity-views-table"
ENTITIES_TABLE = "test-entities-table"
_TENANT_A = "tenant-a"
_CREATE_ONLY = "entity-views:create"
_READ_ONLY = "entity-views:read"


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
        # Seeded FOR REAL rather than stubbed, because the CREATE path's semantic gate
        # resolves the tenant's actual relationship catalog. A plan built on a
        # relationship the catalog does not hold is refused at create with
        # ENTITYVIEW-019 — correct behaviour (pinned below), but if it were the default
        # for this file every create test would be asserting that refusal instead of
        # what it is about.
        repo.upsert_relationship_type(
            _TENANT_A,
            "sch-has-participant",
            name="hasParticipant",
            display_name="Has participant",
            source_types=["person"],
            target_types=["person"],
        )
        yield ddb
        entities_repo._dynamodb_resource = None
        views_repo._dynamodb_resource = None
        views_repo._ll_client = None


# ---------------------------------------------------------------------------
# The archetype bodies, as the catalog serves them
# ---------------------------------------------------------------------------
#
# Deliberately shaped like the SHIPPED event archetype (`entity-view-archetype-event`
# 1.0.0): a top-level `header`, six sections whose ids and components match, and a
# `graph` block with a launcher point. Substituting a made-up body would let a test pass
# against a composition the platform does not ship.

_ARCHETYPE_EVENT = {
    "schemaVersion": "1",
    "entityTypeId": "${entity_type_id}",
    "scope": "tenant",
    "arrangement": "stacked",
    "header": {"titleBinding": "name", "subtitleBindings": ["description"], "keyArt": False},
    "sections": [
        {
            "id": "schedule",
            "component": "timeline",
            "label": "Schedule",
            "placement": {"zone": "a", "span": 2},
            "bindings": {"fields": ["startDate", "endDate"]},
        },
        {
            "id": "participants",
            "component": "relationship-table",
            "label": "Participants",
            "placement": {"zone": "a"},
            # `edgeFields` is carried because the SHIPPED archetype carries it, and it is
            # the key that breaks the create: a tenant whose `hasParticipant` does not
            # declare `role` (see `_resolution_inputs`) makes an unpruned reference a
            # blocking ENTITYVIEW-028. The fixture dropped it and the suite could not see
            # the defect.
            "relationshipProfile": {
                "relationshipType": "hasParticipant",
                "edgeFields": ["role"],
            },
        },
        {
            "id": "venue",
            "component": "map",
            "label": "Venue",
            "placement": {"zone": "b"},
            "bindings": {"fields": ["coordinates"]},
        },
        {
            "id": "assets",
            "component": "asset-gallery",
            "label": "Footage",
            "placement": {"zone": "b"},
        },
        {
            "id": "details",
            "component": "metadata-table",
            "label": "Details",
            "placement": {"zone": "b"},
        },
        {
            "id": "graph",
            "component": "graph-launcher",
            "label": "Explore",
            "placement": {"zone": "b"},
        },
    ],
    "graph": {
        "enabled": True,
        "defaultDepth": 2,
        "allowedDepths": [1, 2, 3],
        "launchPoints": {"launcherSection": True},
    },
}


class _FakeTemplates:
    """Stands in for the gateway. Records what it was asked, and can refuse."""

    def __init__(self, *, bodies=None, version="1.0.0") -> None:
        self._bodies = bodies if bodies is not None else {}
        self._version = version
        self.version_calls: list[dict] = []
        self.body_calls: list[dict] = []

    def latest_release_version(self, *, plane, entry_id, tenant_id):
        self.version_calls.append({"plane": plane, "entry_id": entry_id, "tenant_id": tenant_id})
        return self._version

    def release_body(self, *, plane, entry_id, version, tenant_id):
        self.body_calls.append(
            {"plane": plane, "entry_id": entry_id, "version": version, "tenant_id": tenant_id}
        )
        return self._bodies.get(entry_id)


#: Every archetype id serves the same body by default. The tests that care about WHICH
#: archetype was chosen assert on ``chosen.entryId`` and on the gateway's recorded calls,
#: so one body is enough — and it means a test about answers cannot accidentally pass
#: because the wrong archetype happened to be missing.
_ALL_ARCHETYPE_BODIES = {
    f"entity-view-archetype-{name}": _ARCHETYPE_EVENT
    for name in ("event", "media", "hierarchy", "custom")
}


@pytest.fixture
def stub_templates(monkeypatch, views_modules):
    """Swap the wizard route module's gateway singleton.

    Reached through ``views_modules`` for the reason the sibling drift test documents:
    the conftest loads views_api in a swap window and deletes ``routes.*`` on the way
    out, so a bare ``import routes.wizard`` here would find the wrong package.
    """

    def _install(*, bodies=None, version="1.0.0"):
        fake = _FakeTemplates(
            bodies=_ALL_ARCHETYPE_BODIES if bodies is None else bodies, version=version
        )
        monkeypatch.setattr(views_modules["generation"], "_templates", fake)
        # The route memoizes archetype bodies per CONTAINER, keyed by (entry_id, version) —
        # sound in production because a published release is immutable, and a landmine in a
        # test process where two tests serve different bodies under the same version. Reset
        # it here for the same reason the conftest resets the resolver's validator: container
        # state has to be per-test or the first test to warm it hands its answer to the rest.
        views_modules["generation"]._BODY_MEMO.clear()
        return fake

    return _install


def _event_shaped_inputs():
    """Registry facts that make ``person`` read as an EVENT with a bindable venue.

    Injected rather than seeded, because the facts come from the Schema Service's
    compiled artifact + capabilities document and there is no endpoint in a moto test.
    The resolver's own behaviour is asserted in ``infra/test_semantic_resolution*``; what
    these tests are about is what the ROUTE does with the facts once it has them.
    """
    from domain.view_semantics import FieldSet, RelationshipContract, ResolutionInputs

    return ResolutionInputs(
        field_sets={
            "person": FieldSet(
                names=frozenset({"name", "description", "startDate", "endDate", "coordinates"}),
                types={
                    "name": "string",
                    "description": "string",
                    "startDate": "date",
                    "endDate": "date",
                    "coordinates": "geoPoint",
                },
            )
        },
        relationship_types={
            "hasParticipant": RelationshipContract(
                id="hasParticipant",
                source_types=frozenset({"person"}),
                target_types=frozenset({"person"}),
                # A tenant catalog whose `hasParticipant` carries no `role` (the shipped one
                # does). The archetype binds `role`, so the plan must prune it — and the plan can only see this because `_plan` resolves
                # its facts FROM THE ARCHETYPE BODY (the second resolve). It used to resolve
                # from `{}`, which left `edge_fields=None` and skipped the pruning entirely.
                edge_fields=frozenset({"confidence", "note"}),
            )
        },
        relationship_catalog_authoritative=True,
        asset_predicate_fields=frozenset({"assetType"}),
    )


def _minimal_inputs():
    """A type that declares almost nothing — the minimal-type case.

    One string field, no relationships, no asset plane. Every archetype section that
    binds something lands hidden, which is what the can't-bind note and the CTA's
    visible-section count are about.
    """
    from domain.view_semantics import FieldSet, ResolutionInputs

    return ResolutionInputs(
        field_sets={"person": FieldSet(names=frozenset({"name"}), types={"name": "string"})},
        relationship_types={},
        relationship_catalog_authoritative=True,
        asset_predicate_fields=frozenset(),
    )


@pytest.fixture
def stub_inputs(monkeypatch, views_modules):
    """Inject the registry facts the plan is derived from.

    Defaults to the event-shaped type above; pass ``inputs=`` for the minimal case.
    Patched on the WIZARD module's own reference, so the semantic gate the create path runs
    still resolves for real — a wizard draft must be judged by the actual validator, not
    by a stub that agrees with the plan by construction.

    That asymmetry is deliberate and it has a limit worth naming: the FIELD facts are
    unresolvable in a moto test (they come from the Schema Service's compiled artifact),
    so the gate sees ``field_sets=None`` and SKIPS every field-level rule
    (``fieldSetResolved: false`` on any refusal here). The relationship catalog, which
    the gate does NOT skip, is seeded for real in ``tables`` for exactly that reason.
    """

    def _install(inputs=None):
        resolved = _event_shaped_inputs() if inputs is None else inputs
        # The DEFINITION argument is recorded, because which document the resolver is asked
        # about is the whole of the edge-field story: `build_resolution_inputs` resolves edge
        # metadata only for the relationship types the passed document binds, and the plan
        # used to pass `{}` — which left `edge_fields=None`, skipped `_prune_references`, and
        # sent the shipped archetype's unbindable `role` column to the create gate. A stub
        # that ignored its argument made the suite unable to see any of that.
        seen: list[Any] = []

        def _resolve(definition, *_args, **_kwargs):
            seen.append(definition)
            return resolved

        monkeypatch.setattr(views_modules["generation"], "build_resolution_inputs", _resolve)
        return seen

    return _install


@pytest.fixture(autouse=True)
def _default_inputs(stub_inputs):
    """Every test plans against the event-shaped type unless it says otherwise."""
    return stub_inputs()


def _event(
    method: str,
    path: str,
    *,
    body=None,
    path_params=None,
    tenant_id=_TENANT_A,
    permissions=_CREATE_ONLY,
    user="sam@example.com",
) -> dict:
    claims = {"custom:tenant_id": tenant_id, "sub": user}
    if permissions:
        claims["custom:permissions"] = permissions
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": {},
        "requestContext": {"authorizer": {"claims": claims}, "requestId": "test-req-id"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _plan_event(**kwargs):
    body = {"entityTypeId": "person", "answers": kwargs.pop("answers", {})}
    body.update(kwargs.pop("body", {}))
    return _event("POST", "/entity-views/wizard/plan", body=body, **kwargs)


def _draft_event(**kwargs):
    body = {"entityTypeId": "person", "answers": kwargs.pop("answers", {})}
    body.update(kwargs.pop("body", {}))
    return _event("POST", "/entity-views/wizard/draft", body=body, **kwargs)


def _progress_event(method, *, entity_type_id="person", body=None, **kwargs):
    return _event(
        method,
        f"/entity-views/{entity_type_id}/wizard",
        body=body,
        path_params={"entity_type_id": entity_type_id},
        **kwargs,
    )


def _data(response) -> dict:
    return json.loads(response["body"])["data"]


def _error(response) -> dict:
    return json.loads(response["body"])["error"]


def _views_repo():
    from infra.views_repository import ViewsRepository

    return ViewsRepository()


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


class TestThePlan:
    def test_it_plans_from_the_current_release_of_the_recommended_archetype(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The version is DISCOVERED, never pinned — a re-released archetype must reach
        the wizard without a deploy, which is the currency promise this test exists for.
        """
        fake = stub_templates(version="2.3.0")
        response = views_handler(_plan_event(), lambda_context)

        assert response["statusCode"] == 200
        assert fake.version_calls == [
            {
                "plane": "resource",
                "entry_id": "entity-view-archetype-event",
                "tenant_id": _TENANT_A,
            }
        ]
        assert fake.body_calls[0]["version"] == "2.3.0"
        assert _data(response)["chosen"]["version"] == "2.3.0"

    def test_the_recommendation_and_the_chosen_base_are_separate_facts(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """An author's own override must never be presented as the engine's conclusion.

        These facts read as an EVENT (an interval plus a live participant contract); the
        author says ``media``. Both have to be on the wire, and ``override`` has to say
        which is which — a single ``baseTemplate`` would make the card lie.
        """
        stub_templates()
        response = views_handler(
            _plan_event(answers={"startingPoint": "template", "kind": "media"}), lambda_context
        )

        data = _data(response)
        assert data["recommendation"]["archetype"] == "event"
        assert data["recommendation"]["baseTemplate"] == "entity-view-archetype-event"
        assert data["chosen"]["archetype"] == "media"
        assert data["chosen"]["override"] is True
        assert data["chosen"]["entryId"] == "entity-view-archetype-media"

    def test_taking_the_recommendation_is_not_an_override(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        data = _data(views_handler(_plan_event(), lambda_context))
        assert data["chosen"]["archetype"] == data["recommendation"]["archetype"]
        assert data["chosen"]["override"] is False

    def test_a_blank_start_uses_the_custom_archetype_not_an_empty_document(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The wizard's promise is that the author never lands on an empty canvas."""
        stub_templates()
        response = views_handler(_plan_event(answers={"startingPoint": "blank"}), lambda_context)
        assert _data(response)["chosen"]["entryId"] == "entity-view-archetype-custom"

    def test_the_ai_path_is_refused_rather_than_quietly_downgraded(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """It is a legal ANSWER with no DETERMINISTIC plan. `POST wizard/generate` is the
        route that has a model behind it; planning the recommended archetype here would hand
        back a rules draft labelled as an AI one.

        The message names that route rather than naming a later phase — which was true until AI generation
        shipped and would then have told a client the feature does not exist while it does.
        """
        stub_templates()
        response = views_handler(_plan_event(answers={"startingPoint": "ai"}), lambda_context)
        assert response["statusCode"] == 400
        assert "wizard/generate" in _error(response)["message"]

    def test_every_section_carries_the_signal_that_put_it_there(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        sections = _data(views_handler(_plan_event(), lambda_context))["sections"]
        assert sections, "the plan returned no sections"
        assert all(section["signal"] for section in sections)

    def test_the_header_block_rides_the_plan_with_its_authored_keys_intact(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The review step always renders a header row, and the header is a TOP-LEVEL
        block rather than a section — so it cannot be read out of ``sections``. Its keys
        are authored camelCase: an envelope that re-keyed them would leave the surface
        rendering a header that does not exist.
        """
        stub_templates()
        header = _data(views_handler(_plan_event(), lambda_context))["headerDefault"]
        assert header["titleBinding"] == "name"
        assert header["keyArt"] is False

    def test_the_cta_count_is_the_included_sections_not_the_plan_rows(
        self, tables, views_handler, lambda_context, stub_templates, stub_inputs
    ):
        """The mockup's "8 sections" counts plan ROWS including a hidden one (confessed
        mock artifact). A hidden row is in the plan and NOT on the page, so counting rows
        would promise the author content they will not get.
        """
        stub_templates()
        stub_inputs(_minimal_inputs())
        data = _data(views_handler(_plan_event(), lambda_context))
        included = [s for s in data["sections"] if s["includedByDefault"]]
        assert data["includedSectionCount"] == len(included)
        assert data["includedSectionCount"] < len(data["sections"]), (
            "this minimal type binds almost nothing, so some sections must be hidden — "
            "otherwise the assertion above is vacuous"
        )

    def test_an_excluded_section_lowers_the_count_the_cta_shows(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The count is what the author is ABOUT TO GET, which is not the same question
        as what the rules could bind — the two differ the moment an answer excludes
        something.
        """
        stub_templates()
        with_graph = _data(views_handler(_plan_event(answers={"graph": True}), lambda_context))
        without = _data(views_handler(_plan_event(answers={"graph": False}), lambda_context))
        assert without["includedSectionCount"] == with_graph["includedSectionCount"] - 1

    def test_the_cannot_bind_list_names_what_the_type_cannot_support(
        self, tables, views_handler, lambda_context, stub_templates, stub_inputs
    ):
        """The honest can't-bind note. A minimal type binds neither the map's geo field
        nor the participants relationship, and the author is entitled to know before the
        draft is created rather than after.
        """
        stub_templates()
        stub_inputs(_minimal_inputs())
        rows = _data(views_handler(_plan_event(), lambda_context))["cannotBind"]
        assert {row["sectionId"] for row in rows} >= {"venue", "participants"}
        assert all(row["outcome"] in {"hidden", "reference-removed"} for row in rows)

    def test_the_plan_resolves_its_facts_FROM_THE_ARCHETYPE_BODY(
        self, tables, views_handler, lambda_context, stub_templates, _default_inputs
    ):
        """Two resolves, and the second one is not optional.

        ``build_resolution_inputs`` resolves edge metadata only for the relationship types
        the passed DOCUMENT binds. The first pass has no document (``{}``) and is enough to
        pick the archetype; the second must pass the fetched BODY, or ``edge_fields`` stays
        ``None``, ``_prune_references`` skips, and the shipped archetype's unbindable ``role``
        column reaches the create gate as a blocking ENTITYVIEW-028.
        """
        stub_templates()
        views_handler(_plan_event(), lambda_context)

        assert len(_default_inputs) == 2, "the plan must resolve twice — discovery, then body"
        assert _default_inputs[0] == {}, "discovery has no document yet"
        planned_against = _default_inputs[1]
        assert isinstance(planned_against, dict) and planned_against.get("sections"), (
            "the second resolve must be given the ARCHETYPE BODY, so the relationship types "
            "the plan is about to bind get their edge metadata resolved"
        )
        assert any(section.get("id") == "participants" for section in planned_against["sections"])

    def test_it_prunes_an_edge_column_the_relationship_does_not_carry(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The event archetype binds ``role``; this tenant's ``hasParticipant`` carries only
        ``confidence`` and ``note``.

        The plan MUST prune it, because the create's semantic gate resolves edge fields for real
        and refuses an unbindable one with ENTITYVIEW-028. This only works because ``_plan``
        resolves its facts FROM THE ARCHETYPE BODY — resolving from ``{}`` left
        ``edge_fields=None``, which SKIPS the pruning, and the reference reached the gate
        intact on every event run.
        """
        stub_templates()
        data = _data(views_handler(_plan_event(), lambda_context))
        participants = next(s for s in data["sections"] if s["sectionId"] == "participants")

        assert participants["hidden"] is False, "the relationship exists; only a column does not"
        assert participants["droppedBinding"] == "edgeFields.role"
        row = next(r for r in data["cannotBind"] if r["sectionId"] == "participants")
        assert row["outcome"] == "reference-removed"
        # NOT `fieldsNotAvailable`: an edge column is not a missing field on the entity type,
        # and saying so sent the author to the wrong schema.
        assert row["reason"] == "referenceNotCarried"

    def test_a_type_that_binds_everything_has_nothing_to_confess(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The can't-bind note must not manufacture a worry.

        Same facts, but an archetype whose edge column the contract actually carries — so
        every section binds, nothing is pruned, and the list is empty.
        """
        body = {
            **_ARCHETYPE_EVENT,
            "sections": [
                {
                    **section,
                    "relationshipProfile": {
                        "relationshipType": "hasParticipant",
                        "edgeFields": ["note"],
                    },
                }
                if section["id"] == "participants"
                else section
                for section in _ARCHETYPE_EVENT["sections"]
            ],
        }
        stub_templates(bodies=dict.fromkeys(_ALL_ARCHETYPE_BODIES, body))
        data = _data(views_handler(_plan_event(), lambda_context))
        assert data["cannotBind"] == []
        assert all(not section["hidden"] for section in data["sections"])

    def test_the_header_row_confesses_a_title_this_type_does_not_declare(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Publish rule 026 refuses an unresolvable title binding, and the header is not a
        section — so the can't-bind walk over sections could not find it and the wizard
        created a draft that could never publish, for a reason the author never saw.
        """
        body = {**_ARCHETYPE_EVENT, "header": {"titleBinding": "gameTitle", "keyArt": False}}
        stub_templates(bodies=dict.fromkeys(_ALL_ARCHETYPE_BODIES, body))
        data = _data(views_handler(_plan_event(), lambda_context))

        assert data["headerUnbindable"] == "gameTitle"
        row = next(r for r in data["cannotBind"] if r["sectionId"] == "header")
        assert row["reason"] == "titleFieldNotDeclared"
        assert row["outcome"] == "publish-blocked"

    def test_a_title_the_type_declares_is_not_confessed(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        data = _data(views_handler(_plan_event(), lambda_context))
        # ABSENT rather than null: the envelope drops empty optionals, and the review step
        # renders the note on presence.
        assert "headerUnbindable" not in data
        assert all(row["sectionId"] != "header" for row in data["cannotBind"])

    def test_it_says_whether_a_draft_already_exists(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The resume pre-check. A CTA offered without it is a CTA that 409s."""
        stub_templates()
        assert _data(views_handler(_plan_event(), lambda_context))["hasDraft"] is False

        views_handler(_draft_event(), lambda_context)
        assert _data(views_handler(_plan_event(), lambda_context))["hasDraft"] is True

    def test_it_writes_nothing(self, tables, views_handler, lambda_context, stub_templates):
        stub_templates()
        views_handler(_plan_event(), lambda_context)
        assert _views_repo().get_draft(_TENANT_A, "person") is None
        assert _views_repo().get_wizard(_TENANT_A, "person") is None

    def test_read_only_cannot_plan(self, tables, views_handler, lambda_context, stub_templates):
        """gates the entry point on ``create``. "What draft would the platform build
        me" is a question only a principal who may build one gets answered.
        """
        stub_templates()
        response = views_handler(_plan_event(permissions=_READ_ONLY), lambda_context)
        assert response["statusCode"] == 403
        assert _error(response)["code"] == "ENTITYVIEW-009"


class TestTheArchetypeSeam:
    def test_an_unreadable_body_is_a_503_that_names_what_it_tried(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """There is no half a recommendation. A plan composed from nothing would be
        worse than a refusal the author can read and retry.
        """
        stub_templates(bodies={})
        response = views_handler(_plan_event(), lambda_context)
        assert response["statusCode"] == 503
        error = _error(response)
        assert error["code"] == "ENTITYVIEW-034"
        assert error["details"]["entryId"] == "entity-view-archetype-event"
        assert error["details"]["version"] == "1.0.0"

    def test_no_current_release_is_the_same_refusal_without_a_version(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Diagnosed differently from an unreadable body — "the catalog has no release"
        sends the reader somewhere else — so the version is absent rather than invented.
        """
        stub_templates(version=None)
        response = views_handler(_plan_event(), lambda_context)
        assert response["statusCode"] == 503
        assert "version" not in _error(response)["details"]


# ---------------------------------------------------------------------------
# The answers, applied
# ---------------------------------------------------------------------------


class TestAnswersChangeThePlan:
    def test_priorities_reorder_the_document(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        response = views_handler(
            _plan_event(answers={"priorities": ["assets", "schedule"]}), lambda_context
        )
        ids = [section["sectionId"] for section in _data(response)["sections"]]
        assert ids[:2] == ["assets", "schedule"]

    def test_scanning_pushes_the_field_dump_last(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        scanning = _data(views_handler(_plan_event(answers={"scanning": True}), lambda_context))
        reading = _data(views_handler(_plan_event(answers={"scanning": False}), lambda_context))

        assert [s["sectionId"] for s in scanning["sections"]][-1] == "details"
        assert [s["sectionId"] for s in reading["sections"]][-1] != "details", (
            "with scanning off the archetype's own order must survive — otherwise the "
            "answer changes nothing and the assertion above is vacuous"
        )

    def test_graph_off_excludes_the_launcher_and_disables_the_block(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Excluding the launcher and leaving ``graph.enabled`` true produces a draft
        rule 015 refuses (graph enabled, no reachable launch point). The answer is "I do
        not want graph exploration here", so the block goes off with it.
        """
        stub_templates()
        data = _data(views_handler(_plan_event(answers={"graph": False}), lambda_context))
        launcher = next(s for s in data["sections"] if s["sectionId"] == "graph")

        assert launcher["excludedByAnswer"] is True
        assert launcher["includedByDefault"] is False
        assert launcher["hidden"] is False, (
            "answer-excluded is not rule-hidden — conflating them tells the author their "
            "own choice was a schema limitation"
        )
        assert data["graphDefault"]["enabled"] is False

    def test_an_ordering_naming_a_section_this_base_lacks_is_reported_not_refused(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The author changed base after ordering. Refusing would brick the wizard;
        silently dropping it is how an author concludes the wizard ignores them.
        """
        stub_templates()
        data = _data(
            views_handler(
                _plan_event(answers={"priorities": ["schedule", "no-such-section"]}),
                lambda_context,
            )
        )
        assert data["stalePriorities"] == ["no-such-section"]
        assert data["sections"][0]["sectionId"] == "schedule"

    def test_the_explanation_only_mentions_answers_that_did_something(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        quiet = _data(
            views_handler(_plan_event(answers={"priorities": [], "graph": True}), lambda_context)
        )["explanation"]
        loud = _data(views_handler(_plan_event(answers={"graph": False}), lambda_context))[
            "explanation"
        ]

        assert "graph exploration off" not in quiet
        assert "graph exploration off" in loud
        assert "deterministic" in quiet


# ---------------------------------------------------------------------------
# Creating the draft
# ---------------------------------------------------------------------------


class TestTheDraftCreate:
    def test_it_creates_a_draft_stamped_with_wizard_provenance(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        response = views_handler(_draft_event(), lambda_context)
        assert response["statusCode"] == 201, response["body"]

        row = _views_repo().get_draft(_TENANT_A, "person")
        assert row is not None
        assert row["generation_provenance"] == "wizard"

    def test_the_provenance_survives_an_editor_save(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """``build_draft_row`` writes the WHOLE row, so an omitted provenance is an
        ERASED one: the first editor save would relabel a wizard draft ``blank`` and the
        Source column would report tenant-authored for a draft the wizard composed.
        """
        stub_templates()
        views_handler(_draft_event(), lambda_context)
        created = _views_repo().get_draft(_TENANT_A, "person")

        saved = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": created["revision"], "definition": created["definition"]},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:update",
            ),
            lambda_context,
        )
        assert saved["statusCode"] == 200
        assert _views_repo().get_draft(_TENANT_A, "person")["generation_provenance"] == "wizard"
        # And it reaches the EDITOR, which is the only way the publish confirm can know to
        # ask for the supersede acknowledgment.
        assert _data(saved)["generationProvenance"] == "wizard"

    def test_a_hand_authored_draft_reports_blank_provenance(
        self, tables, views_handler, lambda_context
    ):
        """The negative half: an ordinary create must NOT look like a wizard draft, or every
        publish over a live view would demand the wizard's acknowledgment."""
        definition = {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "scope": "tenant",
            "header": {"titleBinding": "name"},
            "sections": [{"id": "s", "component": "metadata-table"}],
        }
        response = views_handler(
            _event(
                "POST",
                "/entity-views",
                body=definition,
                permissions=_CREATE_ONLY,
            ),
            lambda_context,
        )
        assert response["statusCode"] == 201
        assert _data(response)["generationProvenance"] == "blank"

    def test_the_detail_read_carries_the_provenance_the_editor_loads_with(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The DETAIL read is how the editor actually arrives.

        The create response carries the provenance and so does an editor save, but neither is
        the path the author takes: the wizard hands off by NAVIGATING, and the editor then
        loads the draft with ``GET /entity-views/<id>``. If the provenance did not ride that
        read, the supersede acknowledgment would be missing on every publish that
        followed a page load — which is nearly all of them — and a wizard draft would quietly
        replace a live view with no acknowledgment at all. The two routes that were already
        covered would have stayed green throughout.
        """
        stub_templates()
        assert views_handler(_draft_event(), lambda_context)["statusCode"] == 201

        response = views_handler(
            _event(
                "GET",
                "/entity-views/person",
                path_params={"entity_type_id": "person"},
                permissions="entity-views:update",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        assert _data(response)["draft"]["generationProvenance"] == "wizard"

    def test_the_detail_read_reports_blank_for_a_hand_authored_draft(
        self, tables, views_handler, lambda_context
    ):
        """The negative half on the same route: were the read to hard-code ``wizard`` (or were
        ``from_row`` to default to it), every publish over a live view would demand the
        wizard's acknowledgment and the confirm would become the dialog nobody reads.
        """
        definition = {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "scope": "tenant",
            "header": {"titleBinding": "name"},
            "sections": [{"id": "s", "component": "metadata-table"}],
        }
        created = views_handler(
            _event("POST", "/entity-views", body=definition, permissions=_CREATE_ONLY),
            lambda_context,
        )
        assert created["statusCode"] == 201

        response = views_handler(
            _event(
                "GET",
                "/entity-views/person",
                path_params={"entity_type_id": "person"},
                permissions="entity-views:update",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        assert _data(response)["draft"]["generationProvenance"] == "blank"

    def test_the_created_definition_matches_the_plan_the_review_step_showed(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The client sends ANSWERS and the server composes. Both routes plan through ONE
        function for exactly this reason.

        Asserts BODIES, not just ids: an id list would pass while a section's bindings
        differed from what the review step reported, which is the half of "the same draft"
        that actually reaches a reader.
        """
        stub_templates()
        answers = {"priorities": ["assets"], "graph": False}
        planned = _data(views_handler(_plan_event(answers=answers), lambda_context))
        views_handler(_draft_event(answers=answers), lambda_context)

        stored = _views_repo().get_draft(_TENANT_A, "person")["definition"]
        expected = [
            section["sectionId"]
            for section in planned["sections"]
            if not section["excludedByAnswer"]
        ]
        assert [section["id"] for section in stored["sections"]] == expected
        assert stored["graph"]["enabled"] is False

        # Body fidelity: every claim the plan made about a section is true of the document.
        by_id = {section["id"]: section for section in stored["sections"]}
        for row in planned["sections"]:
            if row["excludedByAnswer"]:
                continue
            body = by_id[row["sectionId"]]
            assert body["component"] == row["component"]
            # A hidden row ships INERT — `visible: false` in the document, not absent.
            assert body.get("visible", True) is not row["hidden"] or not row["hidden"]
            if row["hidden"]:
                assert body["visible"] is False
        # And the pruned edge column really is gone from the stored body, not just reported.
        assert by_id["participants"]["relationshipProfile"].get("edgeFields") is None

    def test_excluded_sections_are_left_out_and_hidden_ones_are_not(
        self, tables, views_handler, lambda_context, stub_templates, stub_inputs
    ):
        """A rule-hidden section ships INERT so it turns itself on when the type grows
        what it binds; an author-excluded one is never written at all.
        """
        stub_templates()
        stub_inputs(_minimal_inputs())
        views_handler(_draft_event(body={"excludeSections": ["assets"]}), lambda_context)

        stored = _views_repo().get_draft(_TENANT_A, "person")["definition"]
        ids = [section["id"] for section in stored["sections"]]
        assert "assets" not in ids
        hidden = [s for s in stored["sections"] if s.get("visible") is False]
        assert hidden, "this minimal type binds almost nothing, so hidden sections survive"

    def test_excluding_the_graph_launcher_disables_the_graph_block(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The review step's include toggle used to compose a draft rule 015 refuses.

        The wizard rules made the launcher un-hideable BECAUSE ``graph.launchPoints.launcherSection``
        is a document-level claim the publish gate checks against a visible launcher. The
        review step then added a second removal path — the include toggle — through a second
        composer that knew nothing about the graph block, so turning the row off produced a
        guaranteed ENTITYVIEW-015 on every event and media run.

        One composer now owns the invariant, and this is the row that proves it.
        """
        stub_templates()
        response = views_handler(_draft_event(body={"excludeSections": ["graph"]}), lambda_context)
        assert response["statusCode"] == 201, response["body"]

        stored = _views_repo().get_draft(_TENANT_A, "person")["definition"]
        assert all(section["id"] != "graph" for section in stored["sections"])
        assert stored["graph"]["enabled"] is False

    def test_excluding_a_non_launcher_section_leaves_the_graph_block_alone(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The invariant is about the LAUNCHER, not about exclusion in general — disabling
        the graph because an unrelated section came off would take away an affordance the
        author never touched.
        """
        stub_templates()
        views_handler(_draft_event(body={"excludeSections": ["assets"]}), lambda_context)
        stored = _views_repo().get_draft(_TENANT_A, "person")["definition"]
        assert stored["graph"]["enabled"] is True

    def test_replacing_a_draft_is_ONE_write_that_validation_gates(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """discard-and-recreate lands as a single unconditional write, after validation.

        The client did the delete itself first, which has a window where the author has
        NEITHER draft — and the semantic gate is entitled to refuse the create, which left them
        there permanently with nothing on screen saying their old draft was gone.
        """
        stub_templates()
        views_handler(_draft_event(), lambda_context)
        first = _views_repo().get_draft(_TENANT_A, "person")
        assert first is not None

        replaced = views_handler(
            _draft_event(
                body={"replaceExistingDraft": True},
                permissions="entity-views:create,entity-views:delete",
            ),
            lambda_context,
        )
        assert replaced["statusCode"] == 201, replaced["body"]
        row = _views_repo().get_draft(_TENANT_A, "person")
        assert row is not None
        assert row["revision"] == INITIAL_REVISION
        assert row["generation_provenance"] == "wizard"

    def test_a_refused_replace_leaves_the_existing_draft_intact(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The whole reason the replace lives on the server: a refusal must cost nothing.

        An unknown excluded id is refused BEFORE any write, so the draft the author already
        had is still there — which a client-side delete-then-create could not promise.
        """
        stub_templates()
        views_handler(_draft_event(), lambda_context)
        before = _views_repo().get_draft(_TENANT_A, "person")

        refused = views_handler(
            _draft_event(
                body={"replaceExistingDraft": True, "excludeSections": ["not-a-section"]},
                permissions="entity-views:create,entity-views:delete",
            ),
            lambda_context,
        )
        assert refused["statusCode"] == 400
        assert _views_repo().get_draft(_TENANT_A, "person") == before

    def test_replacing_a_draft_needs_the_delete_capability(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Replacing destroys a draft, so it needs the capability that destroys drafts.

        Refused before the write, and named: a create-only author who could replace would be
        deleting through a door labelled create.
        """
        stub_templates()
        views_handler(_draft_event(), lambda_context)
        before = _views_repo().get_draft(_TENANT_A, "person")

        response = views_handler(
            _draft_event(body={"replaceExistingDraft": True}, permissions=_CREATE_ONLY),
            lambda_context,
        )
        assert response["statusCode"] == 403
        assert _error(response)["code"] == "ENTITYVIEW-009"
        assert _views_repo().get_draft(_TENANT_A, "person") == before

    def test_the_two_resolves_agree_about_the_archetype(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The base is chosen from the FIRST pass and the plan is built from the SECOND.

        They must name the same archetype, or the recommendation card would describe one
        ladder result while the sections came from another. They do by construction — the
        second pass only adds edge metadata, which the ladder never reads — and this is the
        row that keeps it true.
        """
        stub_templates()
        data = _data(views_handler(_plan_event(), lambda_context))
        assert data["chosen"]["archetype"] == data["recommendation"]["archetype"]
        assert data["chosen"]["entryId"] == data["recommendation"]["baseTemplate"]

    def test_an_unknown_excluded_section_is_refused(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The client is planning against a different body than the one it is
        instantiating, so the draft it would produce is not the one anyone approved.
        Ignoring the id would ship exactly that draft.
        """
        stub_templates()
        response = views_handler(
            _draft_event(body={"excludeSections": ["not-a-section", "assets"]}), lambda_context
        )
        assert response["statusCode"] == 400
        error = _error(response)
        assert error["code"] == "ENTITYVIEW-036"
        assert error["details"]["sectionIds"] == ["not-a-section"]
        assert _views_repo().get_draft(_TENANT_A, "person") is None

    def test_the_draft_goes_through_the_same_ad6_gate(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Excluding every content section leaves a page of pure chrome.

        The SAVE gate accepts it — rules 024/025 are publish-only by design, because a
        draft mid-composition legitimately has nothing in it yet — and the PUBLISH gate
        refuses it. That is the AC's "minimal types state prerequisites for the publish
        gate": the wizard is not exempt from the gate, and the gate is not moved earlier
        to make the wizard look stricter than the platform is.
        """
        stub_templates()
        created = views_handler(
            _draft_event(
                body={
                    "excludeSections": [
                        "schedule",
                        "participants",
                        "venue",
                        "assets",
                        "details",
                    ]
                }
            ),
            lambda_context,
        )
        assert created["statusCode"] == 201

        published = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                body={},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:publish",
            ),
            lambda_context,
        )
        assert published["statusCode"] == 422
        codes = {row["code"] for row in _error(published)["details"]["errors"]}
        assert "ENTITYVIEW-025" in codes

    def test_a_plan_built_on_a_relationship_the_catalog_lost_is_refused_not_shipped(
        self, tables, views_handler, lambda_context, stub_templates, stub_inputs, monkeypatch
    ):
        """The plan and the gate resolve the same registry — and when they disagree, the
        GATE wins and the author gets a real refusal.

        In production both read ``build_resolution_inputs``, so a relationship the tenant
        does not hold leaves the participants section hidden with its reference stripped
        and the create passes. The disagreement is still reachable: a relationship type
        withdrawn between the review step and the CTA. What must NOT happen is a draft
        written with a dangling reference that only fails later, at publish, for reasons
        the author cannot connect to anything they did.
        """
        stub_templates()
        stub_inputs()  # the plan believes `hasParticipant` exists...

        import infra.repositories as entities_repo

        # ...and the catalog no longer holds it.
        entities_repo.EntityRepository().upsert_relationship_type(
            _TENANT_A,
            "sch-has-participant",
            name="hasParticipant",
            display_name="Has participant",
            source_types=["person"],
            target_types=["person"],
            status="deprecated",
        )

        response = views_handler(_draft_event(), lambda_context)
        assert response["statusCode"] == 422
        error = _error(response)
        assert error["code"] == "ENTITYVIEW-010"
        assert {row["code"] for row in error["details"]["errors"]} == {"ENTITYVIEW-019"}
        assert _views_repo().get_draft(_TENANT_A, "person") is None

    def test_an_unknown_entity_type_is_refused_by_the_gate(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        response = views_handler(
            _draft_event(body={"entityTypeId": "no-such-type"}), lambda_context
        )
        assert response["statusCode"] == 422
        assert _error(response)["code"] == "ENTITYVIEW-002"

    def test_a_second_create_collides_rather_than_overwriting(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The resume path offers open-existing / discard-and-recreate; the server still
        refuses the race the client's pre-check cannot close.
        """
        stub_templates()
        assert views_handler(_draft_event(), lambda_context)["statusCode"] == 201
        second = views_handler(_draft_event(), lambda_context)
        assert second["statusCode"] == 409
        assert _error(second)["code"] == "ENTITYVIEW-004"

    def test_a_successful_create_consumes_the_saved_answers(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Otherwise the management surface shows ``◔ Wizard in progress`` beside the
        draft that wizard already produced.
        """
        stub_templates()
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "template"}}),
            lambda_context,
        )
        assert _views_repo().get_wizard(_TENANT_A, "person") is not None

        views_handler(_draft_event(), lambda_context)
        assert _views_repo().get_wizard(_TENANT_A, "person") is None

    def test_read_only_cannot_create(self, tables, views_handler, lambda_context, stub_templates):
        stub_templates()
        response = views_handler(_draft_event(permissions=_READ_ONLY), lambda_context)
        assert response["statusCode"] == 403
        assert _views_repo().get_draft(_TENANT_A, "person") is None


# ---------------------------------------------------------------------------
# Save & finish later / resume / discard
# ---------------------------------------------------------------------------


class TestWizardProgress:
    def test_save_then_resume_round_trips_the_answers(self, tables, views_handler, lambda_context):
        saved = views_handler(
            _progress_event(
                "PUT",
                body={
                    "answers": {
                        "startingPoint": "template",
                        "kind": "event",
                        "priorities": ["schedule"],
                        "graph": False,
                        "scanning": True,
                    },
                    "step": "review",
                },
            ),
            lambda_context,
        )
        assert saved["statusCode"] == 200
        assert _data(saved)["revision"] == 1

        resumed = _data(views_handler(_progress_event("GET"), lambda_context))
        assert resumed["answers"]["kind"] == "event"
        assert resumed["answers"]["priorities"] == ["schedule"]
        assert resumed["answers"]["graph"] is False
        assert resumed["step"] == "review"
        assert resumed["updatedBy"] == "sam@example.com"

    def test_the_definition_contract_stays_closed(self, tables, views_handler, lambda_context):
        """The answers live on their OWN row under their own ``row_kind``. Putting them
        in the definition would push authoring scratch into the document every consumer
        renders and every version row stores forever.

        The SK is read off the raw table because the repository strips key attributes on
        read, and the claim being made here is about the key.
        """
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        raw = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(VIEWS_TABLE)
            .get_item(Key={"PK": f"TENANT#{_TENANT_A}", "SK": "VIEW#person#WIZARD"})
        )
        item = raw["Item"]
        assert item["row_kind"] == "WIZARD"
        assert "definition" not in item
        assert item["answers"]["startingPoint"] == "blank"

    def test_the_review_steps_include_toggles_survive_a_save_and_resume(
        self, tables, views_handler, lambda_context
    ):
        """Plain data loss otherwise: "Save & finish later" from the review step dropped
        every toggle, and the resume silently re-enabled the sections the author had
        turned off. Stored ALONGSIDE the answers, because an exclusion is a decision about
        one particular plan rather than an answer.
        """
        views_handler(
            _progress_event(
                "PUT",
                body={
                    "answers": {"startingPoint": "template"},
                    "step": "review",
                    "excludeSections": ["assets", "graph"],
                },
            ),
            lambda_context,
        )
        resumed = _data(views_handler(_progress_event("GET"), lambda_context))
        assert resumed["excludeSections"] == ["assets", "graph"]

    def test_a_stale_revision_is_refused_with_the_revision_to_adopt(
        self, tables, views_handler, lambda_context
    ):
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "template"}, "revision": 1}),
            lambda_context,
        )

        stale = views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}, "revision": 1}),
            lambda_context,
        )
        assert stale["statusCode"] == 409
        error = _error(stale)
        assert error["code"] == "ENTITYVIEW-033"
        assert error["details"]["currentRevision"] == 2

    def test_a_concurrently_discarded_row_is_refused_with_no_revision_to_adopt(
        self, tables, views_handler, lambda_context
    ):
        """The remedy differs here, so the message must too: there is no revision to adopt.

        Reporting ``currentRevision: None`` under "adopt it and retry" would send the client
        into a retry loop against a row that no longer exists.
        """
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        _views_repo().delete_wizard(_TENANT_A, "person")

        stale = views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}, "revision": 1}),
            lambda_context,
        )
        assert stale["statusCode"] == 409
        error = _error(stale)
        assert error["code"] == "ENTITYVIEW-033"
        assert "currentRevision" not in error.get("details", {})
        assert "discarded" in error["message"]

    def test_a_create_over_existing_answers_is_the_same_refusal(
        self, tables, views_handler, lambda_context
    ):
        """ONE code for both, because the remedy is identical: adopt
        ``details.currentRevision`` and write again. A second code whose remedy matched
        would be a distinction no client could act on.
        """
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        again = views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "template"}}),
            lambda_context,
        )
        assert again["statusCode"] == 409
        assert _error(again)["code"] == "ENTITYVIEW-033"
        assert _error(again)["details"]["currentRevision"] == 1

    def test_resume_reports_an_existing_draft_and_how_it_was_made(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """ "Resume" and "a draft already exists" have to be known together, or the
        surface offers a CTA that then fails. And "open the draft you already made" is a
        different sentence from "you have a hand-authored draft on this type".
        """
        stub_templates()
        views_handler(_draft_event(), lambda_context)
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )

        resumed = _data(views_handler(_progress_event("GET"), lambda_context))
        assert resumed["hasDraft"] is True
        assert resumed["draftGenerationProvenance"] == "wizard"

    def test_resuming_nothing_is_a_404(self, tables, views_handler, lambda_context):
        response = views_handler(_progress_event("GET"), lambda_context)
        assert response["statusCode"] == 404
        # Its OWN code, not the view's 006: a resume surface has to tell "you have nothing
        # saved" from "this type has no view to edit".
        assert _error(response)["code"] == "ENTITYVIEW-037"

    def test_discard_needs_only_create(self, tables, views_handler, lambda_context):
        """Abandoning a wizard destroys no view, no version and no draft. Gating it on
        ``entity-views:delete`` would make walking away need a lifecycle-destructive
        capability — a trap for an author who can start one.
        """
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        response = views_handler(
            _progress_event("DELETE", permissions=_CREATE_ONLY), lambda_context
        )
        assert response["statusCode"] == 204
        assert _views_repo().get_wizard(_TENANT_A, "person") is None

    def test_discarding_nothing_is_a_404(self, tables, views_handler, lambda_context):
        response = views_handler(_progress_event("DELETE"), lambda_context)
        assert response["statusCode"] == 404

    def test_saved_answers_are_partitioned(self, tables, views_handler, lambda_context):
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        other = views_handler(_progress_event("GET", tenant_id="tenant-b"), lambda_context)
        assert other["statusCode"] == 404

    def test_an_unknown_answer_vocabulary_is_a_400_not_a_500(
        self, tables, views_handler, lambda_context
    ):
        response = views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "telepathy"}}),
            lambda_context,
        )
        assert response["statusCode"] == 400

    def test_read_only_cannot_read_saved_answers(self, tables, views_handler, lambda_context):
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        response = views_handler(_progress_event("GET", permissions=_READ_ONLY), lambda_context)
        assert response["statusCode"] == 403


# ---------------------------------------------------------------------------
# The management surface's view of an in-progress wizard
# ---------------------------------------------------------------------------


class TestTheOverviewSeesTheWizard:
    def test_a_saved_wizard_shows_on_the_overview_row(self, tables, views_handler, lambda_context):
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        response = views_handler(
            _event("GET", "/entity-views/overview", permissions=_CREATE_ONLY), lambda_context
        )
        row = next(item for item in _data(response)["items"] if item["entityTypeId"] == "person")
        assert row["wizardInProgress"] is True
        assert row["wizardUpdatedBy"] == "sam@example.com"

    def test_a_type_with_no_wizard_says_so(self, tables, views_handler, lambda_context):
        response = views_handler(
            _event("GET", "/entity-views/overview", permissions=_CREATE_ONLY), lambda_context
        )
        row = next(item for item in _data(response)["items"] if item["entityTypeId"] == "person")
        assert row["wizardInProgress"] is False

    def test_a_wizard_is_not_reported_as_a_draft(self, tables, views_handler, lambda_context):
        """A wizard is not a draft. Reporting one as the other would put an unpublished
        view on the surface that does not exist.
        """
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "blank"}}), lambda_context
        )
        response = views_handler(
            _event("GET", "/entity-views/overview", permissions=_CREATE_ONLY), lambda_context
        )
        row = next(item for item in _data(response)["items"] if item["entityTypeId"] == "person")
        assert row["hasDraft"] is False
        assert row["status"] == "none"


# ---------------------------------------------------------------------------
# Generating
# ---------------------------------------------------------------------------
#
# Over the REAL resolver with the MODEL stubbed, because what this route claims is about
# ORDER and RECOVERY, not about HTTP or about a provider:
#
#   * the model's output goes through the SAME semantic gate as every other write, at PUBLISH
#     strictness — and whatever the loop accepts, the write also accepts, or the route
#     would 4xx on a request whose whole contract is "there is always a draft";
#   * exactly ONE repair, and a DOWN seam is not repaired (that is a retry, not a repair);
#   * every branch ends in a 201 with a draft, and the outcome says which branch ran;
#   * the model does not get to choose the entity type or the partition;
#   * a fallback still carries `generation_provenance: ai`, because the AI path is HOW the
#     draft came to exist;
#   * the record survives an editor save and rides onto the published version.


class _FakeModels:
    """A scripted models seam. Counts invocations and captures every message list."""

    def __init__(self, *answers):
        from domain.view_generation import ModelAnswer

        self._answers = list(answers) or [ModelAnswer(ok=False)]
        self.calls: list[list[dict[str, str]]] = []
        self.tenant_ids: list[str] = []

    def invoke(self, messages, *, tenant_id):
        self.calls.append(messages)
        self.tenant_ids.append(tenant_id)
        return self._answers[min(len(self.calls) - 1, len(self._answers) - 1)]

    @property
    def count(self) -> int:
        return len(self.calls)


def _model_answer(payload, *, ok: bool = True, model_id: str = "anthropic.claude-x"):
    """A model answer carrying ``payload`` — a dict is JSON-encoded, a str is sent verbatim."""
    from domain.view_generation import ModelAnswer

    text = payload if isinstance(payload, str) else json.dumps(payload)
    return ModelAnswer(ok=ok, text=text, model_id=model_id)


@pytest.fixture
def stub_models(monkeypatch, views_modules):
    """Swap the wizard module's models gateway, and declare the seam CONFIGURED.

    ``generation_configured`` is patched alongside it because the plan route reports it to
    the surface and the real reader is an env pair — a test that stubbed the gateway but
    left the capability false would be asserting a 201 on a path the surface would never
    have offered.
    """

    def _install(*answers):
        fake = _FakeModels(*answers)
        monkeypatch.setattr(views_modules["generation"], "_models", fake)
        monkeypatch.setattr(views_modules["wizard"], "generation_configured", lambda: True)
        return fake

    return _install


def _generate_event(**kwargs):
    body = {"entityTypeId": "person", "answers": kwargs.pop("answers", {"startingPoint": "ai"})}
    body.update(kwargs.pop("body", {}))
    return _event("POST", "/entity-views/wizard/generate", body=body, **kwargs)


def _deterministic_definition(views_handler, lambda_context) -> dict:
    """The document the DETERMINISTIC path composes for this type, then cleaned up.

    Obtained by actually running ``POST wizard/draft`` rather than hand-written, for the
    reason the whole file exists: a hand-written "valid" document is a guess about what the
    publish gate accepts, and a test whose model answer was quietly unacceptable would
    assert the fallback branch while claiming to test the good one. This document is
    acceptable BY CONSTRUCTION — it is the one the platform's own rules produce.
    ``answers={}`` is the deterministic path's own default — ``startingPoint: template`` with
    no ``kind``, which resolves to the RECOMMENDED archetype. That is exactly the archetype
    ``base_for_answers(..., ai_falls_back=True)`` hands the generation route, so the document
    this returns is the document that route's fallback produces.
    """
    response = views_handler(_draft_event(answers={}), lambda_context)
    assert response["statusCode"] == 201, response["body"]
    definition = _data(response)["definition"]
    delete = views_handler(
        _event(
            "DELETE",
            "/entity-views/person/draft",
            path_params={"entity_type_id": "person"},
            permissions="entity-views:create,entity-views:delete",
        ),
        lambda_context,
    )
    assert delete["statusCode"] == 204, delete["body"]
    return definition


class TestGenerationTheGoodCase:
    def test_a_model_document_the_gate_accepts_is_the_draft(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The whole point: the model's own document lands, and the record says so."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        good["sections"][0]["label"] = "Model's own label"
        models = stub_models(_model_answer(good))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201, response["body"]
        data = _data(response)
        assert data["draft"]["definition"]["sections"][0]["label"] == "Model's own label"
        assert data["generation"]["outcome"] == "generated"
        assert data["generation"]["usedModel"] is True
        assert data["generation"]["modelId"] == "anthropic.claude-x"
        assert models.count == 1

    def test_the_draft_row_carries_ai_provenance_and_the_record(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """`ai` is HOW this draft came to exist, and the record is what the page
        renders. Both live on the row, not only on this one response."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer(good))

        views_handler(_generate_event(), lambda_context)

        row = _views_repo().get_draft(_TENANT_A, "person")
        assert row["generation_provenance"] == "ai"
        assert row["generation_record"]["outcome"] == "generated"
        assert row["generation_record"]["usedModel"] is True
        assert row["generation_record"]["bundleFingerprint"]
        assert row["revision"] == INITIAL_REVISION

    def test_the_tenant_rides_on_every_model_call(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The models service resolves the alias, the policy and the provider credentials
        PER TENANT. A call without it resolves against the wrong tenant's model policy."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        models = stub_models(_model_answer(good))

        views_handler(_generate_event(), lambda_context)

        assert models.tenant_ids == [_TENANT_A]

    def test_the_prompt_carries_the_schema_the_catalog_and_the_exemplars(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The rule "the model cannot invent a component" is not enforced by asking nicely —
        it is enforced by ENUMERATING the closed sets in the prompt and refusing anything
        outside them afterwards. The enumeration is what makes the refusal rare."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        models = stub_models(_model_answer(good))

        views_handler(_generate_event(), lambda_context)

        system, user = models.calls[0]
        assert system["role"] == "system"
        # The definition schema itself, not a description of it.
        assert '"entityTypeId"' in system["content"]
        assert "JSON Schema" in system["content"]
        # The closed catalogs.
        assert "relationship-table" in user["content"]
        assert "hasParticipant" in user["content"]
        # And a whole exemplar to clone from.
        assert "timeline" in user["content"]

    def test_the_answers_are_consumed_like_every_other_create(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """A surviving WIZARD row would make the management surface show "wizard in
        progress" next to the draft it produced."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer(good))
        views_handler(
            _progress_event("PUT", body={"answers": {"startingPoint": "ai"}}), lambda_context
        )

        views_handler(_generate_event(), lambda_context)

        assert _views_repo().get_wizard(_TENANT_A, "person") is None


class TestGenerationRepairsExactlyOnce:
    def test_a_refused_document_gets_ONE_repair_and_the_repair_can_land(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        # Valid JSON, structurally fine, and refused by the publish gate: no content section.
        refused = {"schemaVersion": "1", "entityTypeId": "person", "sections": []}
        models = stub_models(_model_answer(refused), _model_answer(good))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        generation = _data(response)["generation"]
        assert generation["outcome"] == "repaired"
        assert generation["usedModel"] is True
        assert [a["kind"] for a in generation["attempts"]] == ["initial", "repair"]
        assert generation["attempts"][0]["findingCount"] >= 1
        assert generation["attempts"][1]["findingCount"] == 0
        assert models.count == 2

    def test_the_repair_turn_is_told_WHAT_was_refused(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """ "Structured errors fed back" is the AC's phrase. A repair prompt that only said
        "try again" would be a second guess, not a repair."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        refused = {"schemaVersion": "1", "entityTypeId": "person", "sections": []}
        models = stub_models(_model_answer(refused), _model_answer(good))

        views_handler(_generate_event(), lambda_context)

        repair_prompt = json.dumps(models.calls[1])
        assert "ENTITYVIEW-" in repair_prompt

    def test_two_refusals_fall_back_and_say_which_kind_of_failure_it_was(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        stub_templates()
        expected = _deterministic_definition(views_handler, lambda_context)
        refused = {"schemaVersion": "1", "entityTypeId": "person", "sections": []}
        models = stub_models(_model_answer(refused), _model_answer(refused))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        data = _data(response)
        assert data["generation"]["outcome"] == "fell-back-invalid"
        assert data["generation"]["usedModel"] is False
        assert data["generation"]["residualFindings"]
        # The fallback IS the deterministic archetype draft — the same document
        # `POST wizard/draft` composes for the same answers.
        assert data["draft"]["definition"] == expected
        assert models.count == 2

    def test_prose_falls_back_with_its_OWN_outcome(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """ "The model wrote prose" points at the prompt; "the model wrote a document our
        rules refuse" points at the catalog. Collapsing them would hide which one to fix."""
        stub_templates()
        stub_models(_model_answer("I cannot help with that."), _model_answer("Still no."))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        assert _data(response)["generation"]["outcome"] == "fell-back-unparseable"

    def test_a_fenced_document_is_accepted(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """Markdown fences are the single most common way a chat model wraps JSON. Treating
        them as prose would fall back on a document that was perfectly good."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer(f"```json\n{json.dumps(good)}\n```"))

        response = views_handler(_generate_event(), lambda_context)

        assert _data(response)["generation"]["outcome"] == "generated"


class TestGenerationWhenTheSeamIsDown:
    def test_a_failed_model_call_is_NOT_repaired(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """A repair turn is for a model that answered BADLY. Re-asking a seam that is down
        is a retry, and retries are the gateway's job — spending the repair on one would
        leave a model that then answered badly with no repair left."""
        stub_templates()
        models = stub_models(_model_answer("", ok=False))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        assert _data(response)["generation"]["outcome"] == "model-unavailable"
        assert models.count == 1

    def test_an_unavailable_model_is_201_WITH_the_deterministic_draft_not_a_503(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The AC asks for "a bounded error with the deterministic draft as recovery". A 503
        would tell an author their type cannot have a page, when what happened is that
        another service did not answer."""
        stub_templates()
        expected = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer("", ok=False))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        assert _data(response)["draft"]["definition"] == expected

    def test_a_fallback_draft_still_carries_ai_provenance(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The AI path is HOW this draft came to exist; the RECORD says which branch made
        the document. Labelling a fallback `wizard` would make the two paths
        indistinguishable on the management surface while telling the author their AI
        request was a rules run."""
        stub_templates()
        stub_models(_model_answer("", ok=False))

        views_handler(_generate_event(), lambda_context)

        row = _views_repo().get_draft(_TENANT_A, "person")
        assert row["generation_provenance"] == "ai"
        assert row["generation_record"]["outcome"] == "model-unavailable"
        assert row["generation_record"]["usedModel"] is False

    def test_an_unconfigured_deployment_is_reported_on_the_plan_not_discovered_at_generate(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """A4-5 applied to a CAPABILITY: an author shown a path guaranteed to fall back has
        been told something false about what this platform can do."""
        stub_templates()

        response = views_handler(_plan_event(), lambda_context)

        # Neither env var is set in this suite, so the seam is unconfigured.
        assert _data(response)["aiGenerationAvailable"] is False

    def test_a_configured_deployment_offers_it(
        self, tables, views_handler, lambda_context, stub_templates, monkeypatch
    ):
        stub_templates()
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://models.internal")
        monkeypatch.setenv("ENTITY_VIEW_MODEL_ALIAS", "entity-view-composer")

        response = views_handler(_plan_event(), lambda_context)

        assert _data(response)["aiGenerationAvailable"] is True


class TestTheModelDoesNotChooseTheTypeOrThePartition:
    def test_a_document_for_a_DIFFERENT_type_is_refused_and_falls_back(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The exemplars ARE whole documents carrying their own `entityTypeId` and the
        instruction is to clone them, so a carried-through type is the EXPECTED mistake.
        Without the check `validate_and_gate` would key the row on it, and the author who
        asked for a Person page would find another type's view replaced."""
        stub_templates()
        expected = _deterministic_definition(views_handler, lambda_context)
        wrong = dict(expected, entityTypeId="organization")
        stub_models(_model_answer(wrong), _model_answer(wrong))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        data = _data(response)
        assert data["generation"]["outcome"] == "fell-back-invalid"
        assert [f["code"] for f in data["generation"]["residualFindings"]] == ["ENTITYVIEW-040"]
        assert data["draft"]["entityTypeId"] == "person"
        assert _views_repo().get_draft(_TENANT_A, "organization") is None

    def test_a_model_chosen_platform_scope_is_refused_and_falls_back(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """`scope: platform` is refused by the write gate with ENTITYVIEW-005. Without a
        FINDING the run would end in a 403 for an author who did nothing wrong."""
        stub_templates()
        expected = _deterministic_definition(views_handler, lambda_context)
        escalating = dict(expected, scope="platform")
        stub_models(_model_answer(escalating), _model_answer(escalating))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        data = _data(response)
        assert [f["code"] for f in data["generation"]["residualFindings"]] == ["ENTITYVIEW-041"]
        assert data["draft"]["definition"]["scope"] == "tenant"
        assert _views_repo().get_draft(SYSTEM_TENANT_ID, "person") is None

    def test_a_structurally_invalid_document_falls_back_rather_than_400ing(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The regression this stage exists for: a document missing `schemaVersion` gives the
        SEMANTIC rules nothing to resolve, so they score zero findings — it would have been
        returned as `generated` and then refused by the write gate with a 400 on a route
        whose whole contract is "there is always a draft"."""
        stub_templates()
        malformed = {"entityTypeId": "person", "sections": []}
        stub_models(_model_answer(malformed), _model_answer(malformed))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201
        data = _data(response)
        assert data["generation"]["outcome"] == "fell-back-invalid"
        assert [f["code"] for f in data["generation"]["residualFindings"]] == ["ENTITYVIEW-001"]

    def test_the_client_cannot_post_a_definition(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """ "AI-generated" has to be a fact about what this service did, not a label a caller
        can assert. The request model has no ``definition`` field and forbids extras, so the
        attempt is REFUSED rather than silently ignored — the stronger answer: a client that
        sent a document and got a 201 back would reasonably believe it landed."""
        stub_templates()
        _deterministic_definition(views_handler, lambda_context)
        models = stub_models(_model_answer({"schemaVersion": "1"}))
        smuggled = {"schemaVersion": "1", "entityTypeId": "person", "sections": [{"id": "mine"}]}

        response = views_handler(_generate_event(body={"definition": smuggled}), lambda_context)

        assert response["statusCode"] == 400
        assert models.count == 0
        assert _views_repo().get_draft(_TENANT_A, "person") is None


class TestGenerationRefusalsAndCollisions:
    def test_it_needs_create(self, tables, views_handler, lambda_context, stub_templates):
        stub_templates()
        response = views_handler(_generate_event(permissions=_READ_ONLY), lambda_context)

        assert response["statusCode"] == 403
        assert _error(response)["code"] == "ENTITYVIEW-009"

    def test_an_existing_draft_is_a_409_BEFORE_the_model_is_paid_for(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """A model invocation costs a tenant's budget. The type has a draft, the author did
        not ask to replace it, and no answer a model could give changes that — so the read
        that decides it happens first. It used to happen inside `validate_and_gate`, AFTER the
        loop, so a plain create over an existing draft burned up to three invocations and then
        answered 409.
        """
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        first = stub_models(_model_answer(good), _model_answer(good))
        views_handler(_generate_event(), lambda_context)
        assert first.count == 1

        models = stub_models(_model_answer(good), _model_answer(good))
        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 409
        assert _error(response)["code"] == "ENTITYVIEW-004"
        assert models.count == 0

    def test_an_unknown_entity_type_is_refused_BEFORE_the_model_is_paid_for(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """Same reasoning, same regression: the type check lives inside `validate_and_gate`,
        which runs after the loop. A type this service will refuse cost up to three
        invocations and then answered ENTITYVIEW-002 — a refusal no model could have avoided.
        """
        stub_templates()
        models = stub_models(_model_answer({"schemaVersion": "1"}))

        response = views_handler(
            _event(
                "POST",
                "/entity-views/wizard/generate",
                body={"entityTypeId": "nonesuch", "answers": {"startingPoint": "ai"}},
            ),
            lambda_context,
        )

        # 422 for ENTITYVIEW-002 (the type does not exist), 503 for ENTITYVIEW-038 (the
        # owner could not be asked). Either is the correct refusal; neither is the model's.
        assert response["statusCode"] in (422, 503)
        assert _error(response)["code"] in ("ENTITYVIEW-002", "ENTITYVIEW-038")
        assert models.count == 0

    def test_replacing_a_draft_needs_delete_and_is_refused_BEFORE_the_model_is_paid_for(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """A model invocation costs a tenant's budget. Spending it for an author who cannot
        land the result is a cost with no possible outcome."""
        stub_templates()
        models = stub_models(_model_answer({"schemaVersion": "1"}))

        response = views_handler(
            _generate_event(body={"replaceExistingDraft": True}), lambda_context
        )

        assert response["statusCode"] == 403
        assert _error(response)["code"] == "ENTITYVIEW-009"
        assert models.count == 0

    def test_replacing_a_draft_with_delete_is_ONE_write(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer(good), _model_answer(good))
        views_handler(_generate_event(), lambda_context)

        response = views_handler(
            _generate_event(
                body={"replaceExistingDraft": True},
                permissions="entity-views:create,entity-views:delete",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 201
        assert _views_repo().get_draft(_TENANT_A, "person")["revision"] == INITIAL_REVISION

    def test_a_stale_saved_answer_vocabulary_is_a_400_not_a_500(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        stub_templates()
        stub_models(_model_answer({"schemaVersion": "1"}))

        response = views_handler(
            _generate_event(answers={"startingPoint": "telepathy"}), lambda_context
        )

        assert response["statusCode"] == 400


class TestTheRecordSurvives:
    def test_an_editor_save_does_not_erase_the_generation_record(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """`build_draft_row` writes the WHOLE row, so an omitted record is an ERASED one —
        and the record is the only evidence that the draft the author is editing was
        repaired and still carries residual findings."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer(good))
        views_handler(_generate_event(), lambda_context)

        response = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": INITIAL_REVISION, "definition": good},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:update",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        row = _views_repo().get_draft(_TENANT_A, "person")
        assert row["generation_provenance"] == "ai"
        assert row["generation_record"]["outcome"] == "generated"

    def test_the_record_rides_onto_the_published_version(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """A published version is the document a tenant's pages actually render, and the
        draft it came from is deleted on publish. "Which model wrote this, was it repaired"
        is asked about a LIVE page far more often than about a draft."""
        stub_templates()
        good = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer(good))
        views_handler(_generate_event(), lambda_context)

        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                body={"revision": INITIAL_REVISION},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:publish",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        version = _views_repo().get_version(_TENANT_A, "person", 1)
        assert version["generation_provenance"] == "ai"
        assert version["generation_record"]["outcome"] == "generated"


def _gate_refused_definition() -> dict:
    """A well-formed definition the WRITE gate refuses, for the last-moment-race rows.

    It binds a relationship type the tenant's catalog does not hold, which is ENTITYVIEW-019 at
    SAVE strictness — the strictness `validate_and_gate` actually runs. Deliberately NOT a
    publish-only violation such as "no content section" (025): that passes the create gate, so
    a test built on one would prove the opposite of what it claims. The `tables` fixture seeds
    exactly one relationship type for real precisely so this refusal is the catalog's, not a
    stub's.
    """
    return {
        "schemaVersion": "1",
        "entityTypeId": "person",
        "scope": "tenant",
        "arrangement": "stacked",
        "header": {"titleBinding": "name", "subtitleBindings": [], "keyArt": False},
        "sections": [
            {
                "id": "details",
                "component": "metadata-table",
                "label": "Details",
                "placement": {"zone": "a"},
            },
            {
                "id": "ghosts",
                "component": "relationship-table",
                "label": "Ghosts",
                "placement": {"zone": "b"},
                "relationshipProfile": {"relationshipType": "noSuchRelationship"},
            },
        ],
    }


class TestTheGateGetsTheLastWord:
    """The narrow race the loop cannot close, and what the route does about it.

    The loop's last staleness probe happens before the repair turn returns, so a republish
    landing between that probe and the write leaves a document the loop VALIDATED and the gate
    REFUSES. Returning the 422 would tell an author they cannot have a page because of a race
    they did not cause, with a valid fallback one function call away.

    Simulated by making the loop's own `validate` permissive while the REAL gate still runs —
    which is precisely the shape of the race: two judgements of one document, taken at two
    instants. No monkeypatching of the gate, because the gate's verdict is the thing under
    test.
    """

    @pytest.fixture
    def blind_loop(self, monkeypatch, views_modules):
        """Make the loop accept anything. The write gate is untouched."""
        monkeypatch.setattr(
            views_modules["generation"], "generation_findings", lambda *_a, **_k: []
        )

    def test_a_gate_refusal_after_the_loop_stores_the_FALLBACK_not_a_422(
        self, tables, views_handler, lambda_context, stub_templates, stub_models, blind_loop
    ):
        stub_templates()
        expected = _deterministic_definition(views_handler, lambda_context)
        models = stub_models(_model_answer(_gate_refused_definition()))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] == 201, response["body"]
        data = _data(response)
        # The model's document is DROPPED and the deterministic fallback is stored instead.
        assert data["draft"]["definition"] == expected
        # And the record says which branch actually produced the document. A record still
        # reading `generated` beside a document the rules composed would be the provenance
        # lying about the one thing it exists to report.
        assert data["generation"]["outcome"] == "fell-back-invalid"
        assert data["generation"]["usedModel"] is False
        # Carrying the GATE's own findings, so an operator can see what it refused.
        assert data["generation"]["residualFindings"]
        # ONE invocation: the recovery does not re-ask. That would be a second call the AC
        # does not allocate, against facts that could move again.
        assert models.count == 1

    def test_the_stored_row_agrees_with_the_response(
        self, tables, views_handler, lambda_context, stub_templates, stub_models, blind_loop
    ):
        """The recovery has to reach the ROW, not only the response body — the page renders
        the row."""
        stub_templates()
        _expected = _deterministic_definition(views_handler, lambda_context)
        stub_models(_model_answer(_gate_refused_definition()))

        views_handler(_generate_event(), lambda_context)

        row = _views_repo().get_draft(_TENANT_A, "person")
        assert row["generation_provenance"] == "ai"
        assert row["generation_record"]["outcome"] == "fell-back-invalid"
        assert row["generation_record"]["usedModel"] is False

    def test_a_refused_FALLBACK_is_NOT_swallowed(
        self,
        tables,
        views_handler,
        lambda_context,
        stub_templates,
        stub_models,
        monkeypatch,
        views_modules,
        blind_loop,
    ):
        """A fallback the gate also refuses is a defect in the shipped archetype rather than a
        race, and the wizard matrix exists to keep it impossible. Swallowing it would
        hide the one failure here worth paging someone about — so it surfaces.

        Without this row the recovery above could be written as a blanket `except`, and a
        genuinely broken archetype would ship a 201 pointing at a page that cannot render.
        """
        stub_templates()
        broken = _gate_refused_definition()
        monkeypatch.setattr(
            views_modules["generation"], "fallback_definition", lambda *_a, **_k: broken
        )
        stub_models(_model_answer(broken))

        response = views_handler(_generate_event(), lambda_context)

        assert response["statusCode"] in (400, 422)
        assert _views_repo().get_draft(_TENANT_A, "person") is None
