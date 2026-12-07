"""Whole-draft regeneration over the REAL Lambda entry.

The AC's load-bearing clause is "produces a new draft leaving current draft/published versions
untouched until the author acts", so most of these rows are about what a rebuild does NOT touch.
The rest are about the dispatch: a rebuild re-runs the recipe that MADE the draft, and the three
provenances without a re-runnable recipe are refused with three different remedies.

Driven over moto with the Templates gateway and the models seam stubbed, for the same reason the
wizard suite is: what this route claims is about ORDER and RECOVERY, not about HTTP.

"""

from __future__ import annotations

import json

import boto3
import pytest
from domain.view_definitions import INITIAL_REVISION
from infra.repositories import SYSTEM_TENANT_ID
from moto import mock_aws

VIEWS_TABLE = "test-entity-views-table"
ENTITIES_TABLE = "test-entities-table"
_TENANT_A = "tenant-a"
_CREATE = "entity-views:create"
_CREATE_UPDATE = "entity-views:create,entity-views:update"
_CREATE_DELETE = "entity-views:create,entity-views:delete"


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
        # Seeded for real: the semantic gate resolves the tenant's actual relationship catalog, and
        # both the candidate and the accept re-run it.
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
# The archetype body the wizard and the rebuild both plan from
# ---------------------------------------------------------------------------

_ARCHETYPE = {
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
            "id": "details",
            "component": "metadata-table",
            "label": "Details",
            "placement": {"zone": "b"},
        },
    ],
}

_ALL_BODIES = {
    f"entity-view-archetype-{name}": _ARCHETYPE
    for name in ("event", "media", "hierarchy", "custom")
}


class _FakeTemplates:
    def __init__(self, *, bodies=None, version="1.0.0") -> None:
        self._bodies = _ALL_BODIES if bodies is None else bodies
        self._version = version

    def latest_release_version(self, *, plane, entry_id, tenant_id):
        return self._version

    def release_body(self, *, plane, entry_id, version, tenant_id):
        return self._bodies.get(entry_id)


class _FakeModels:
    def __init__(self, *answers):
        from domain.view_generation import ModelAnswer

        self._answers = list(answers) or [ModelAnswer(ok=False)]
        self.calls: list[list[dict[str, str]]] = []

    def invoke(self, messages, *, tenant_id):
        self.calls.append(messages)
        return self._answers[min(len(self.calls) - 1, len(self._answers) - 1)]

    @property
    def count(self) -> int:
        return len(self.calls)


def _model_answer(payload, *, ok: bool = True):
    from domain.view_generation import ModelAnswer

    text = payload if isinstance(payload, str) else json.dumps(payload)
    return ModelAnswer(ok=ok, text=text, model_id="anthropic.claude-x")


@pytest.fixture
def stub_templates(monkeypatch, views_modules):
    def _install(*, bodies=None, version="1.0.0"):
        fake = _FakeTemplates(bodies=bodies, version=version)
        monkeypatch.setattr(views_modules["generation"], "_templates", fake)
        views_modules["generation"]._BODY_MEMO.clear()
        return fake

    return _install


@pytest.fixture
def stub_models(monkeypatch, views_modules):
    def _install(*answers):
        fake = _FakeModels(*answers)
        monkeypatch.setattr(views_modules["generation"], "_models", fake)
        return fake

    return _install


def _resolution_inputs():
    from domain.view_semantics import FieldSet, RelationshipContract, ResolutionInputs

    return ResolutionInputs(
        field_sets={
            "person": FieldSet(
                names=frozenset({"name", "description", "startDate", "endDate"}),
                types={
                    "name": "string",
                    "description": "string",
                    "startDate": "date",
                    "endDate": "date",
                },
            )
        },
        relationship_types={
            "hasParticipant": RelationshipContract(
                id="hasParticipant",
                source_types=frozenset({"person"}),
                target_types=frozenset({"person"}),
                edge_fields=frozenset({"participantRole"}),
            )
        },
        relationship_catalog_authoritative=True,
        asset_predicate_fields=frozenset({"assetType"}),
    )


@pytest.fixture(autouse=True)
def _stub_inputs(monkeypatch, views_modules):
    """Inject the registry facts every plan and every gate resolves against."""
    resolved = _resolution_inputs()
    monkeypatch.setattr(
        views_modules["generation"], "build_resolution_inputs", lambda *_a, **_k: resolved
    )


def _event(method, path, *, body=None, path_params=None, permissions=_CREATE, user="sam@x.io"):
    claims = {"custom:tenant_id": _TENANT_A, "sub": user}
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


def _rebuild(method="POST", *, body=None, suffix="", **kwargs):
    return _event(
        method,
        f"/entity-views/person/rebuild{suffix}",
        body=body,
        path_params={"entity_type_id": "person"},
        **kwargs,
    )


def _data(response) -> dict:
    return json.loads(response["body"])["data"]


def _error(response) -> dict:
    return json.loads(response["body"])["error"]


def _views_repo():
    from infra.views_repository import ViewsRepository

    return ViewsRepository()


def _mutate_draft(edit) -> dict:
    """Apply ``edit`` to the stored draft row and write it back.

    The SK is restored explicitly because ``get_draft`` strips the Dynamo keys — a row read back
    and written straight through is missing its own sort key, and moto refuses the PutItem with a
    ValidationException that says nothing about why.
    """
    from domain.view_definitions import draft_sk

    repo = _views_repo()
    row = repo.get_draft(_TENANT_A, "person")
    assert row is not None, "no draft to mutate"
    edit(row)
    row["SK"] = draft_sk("person")
    repo.replace_draft(_TENANT_A, row)
    return row


def _seed_wizard_draft(views_handler, lambda_context) -> dict:
    """Create a real wizard draft — provenance ``wizard`` with its answers stored."""
    response = views_handler(
        _event(
            "POST",
            "/entity-views/wizard/draft",
            body={"entityTypeId": "person", "answers": {}},
        ),
        lambda_context,
    )
    assert response["statusCode"] == 201, response["body"]
    return _data(response)


def _seed_ai_draft(views_handler, lambda_context, stub_models) -> dict:
    """Create a real AI draft by falling the generation back — provenance ``ai``."""
    stub_models(_model_answer("", ok=False))
    response = views_handler(
        _event(
            "POST",
            "/entity-views/wizard/generate",
            body={"entityTypeId": "person", "answers": {"startingPoint": "ai"}},
        ),
        lambda_context,
    )
    assert response["statusCode"] == 201, response["body"]
    return _data(response)["draft"]


# ---------------------------------------------------------------------------
# It touches nothing
# ---------------------------------------------------------------------------


class TestARebuildTouchesNothing:
    def test_it_leaves_the_draft_byte_for_byte_alone(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The AC's clause, and the reason this is a candidate row rather than a replace: an
        author who asked to LOOK at an alternative has not asked to lose their work."""
        stub_templates()
        before = _seed_wizard_draft(views_handler, lambda_context)

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 201, response["body"]
        after = _views_repo().get_draft(_TENANT_A, "person")
        assert after["definition"] == before["definition"]
        assert after["revision"] == before["revision"]
        assert after["updated_at"] == before["updatedAt"]

    def test_it_leaves_the_published_version_and_the_active_pointer_alone(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        published = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                body={"revision": INITIAL_REVISION},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:publish",
            ),
            lambda_context,
        )
        assert published["statusCode"] == 200, published["body"]
        version_before = _views_repo().get_version(_TENANT_A, "person", 1)
        active_before = _views_repo().get_active(_TENANT_A, "person")

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 201, response["body"]
        assert _views_repo().get_version(_TENANT_A, "person", 1) == version_before
        assert _views_repo().get_active(_TENANT_A, "person") == active_before

    def test_the_candidate_is_its_OWN_row_not_a_draft(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """It has no revision, because it is never edited — generated, read, then accepted or
        discarded. A revision would invite an editor to save into it, which would make "rebuilt
        from the current schema" a claim about a document a person had since changed."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)

        views_handler(_rebuild(), lambda_context)

        row = _views_repo().get_rebuild(_TENANT_A, "person")
        assert row is not None
        assert row["row_kind"] == "REBUILD"
        assert "revision" not in row
        assert row["definition"]["entityTypeId"] == "person"


# ---------------------------------------------------------------------------
# What it re-runs is decided by what MADE the draft
# ---------------------------------------------------------------------------


class TestTheDispatch:
    def test_a_wizard_draft_is_REPLANNED_deterministically(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The same `plan_for_answers` the wizard uses, so a rebuild and a fresh wizard run from
        the same answers are the same document — which is what makes the diff a statement about
        the SCHEMA having moved rather than about two planners disagreeing."""
        stub_templates()
        models = stub_models(_model_answer({"schemaVersion": "1"}))
        seeded = _seed_wizard_draft(views_handler, lambda_context)

        response = views_handler(_rebuild(), lambda_context)

        data = _data(response)
        assert data["source"] == "wizard"
        # No model was asked. A deterministic recipe re-run through a model would be a
        # different answer wearing the same provenance.
        assert models.count == 0
        # And no generation block, because there was no run to report. An empty one would read
        # as a run that recorded nothing.
        assert data.get("generation") is None
        assert data["definition"] == seeded["definition"]
        assert data["identical"] is True

    def test_an_ai_draft_is_REGENERATED_with_the_model(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        stub_templates()
        seeded = _seed_ai_draft(views_handler, lambda_context, stub_models)
        better = dict(seeded["definition"])
        better["sections"] = [
            dict(section, label=f"{section['label']} (rebuilt)") for section in better["sections"]
        ]
        models = stub_models(_model_answer(better))

        response = views_handler(_rebuild(), lambda_context)

        data = _data(response)
        assert data["source"] == "ai"
        assert models.count == 1
        assert data["generation"]["outcome"] == "generated"
        assert data["definition"]["sections"][0]["label"].endswith("(rebuilt)")
        assert data["identical"] is False

    def test_a_template_sourced_view_is_refused_and_points_at_RE_ADOPT(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Its upstream is a RELEASE, not a rule set, and the template diff already owns comparing
        against it. Rebuilding from rules would silently sever the lineage the Source column
        reports."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        _mutate_draft(lambda row: row.update(generation_provenance="template"))

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 409
        error = _error(response)
        assert error["code"] == "ENTITYVIEW-042"
        assert error["details"]["remedy"] == "re-adopt"

    def test_a_hand_authored_draft_is_refused(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """There is no recipe to re-run. Composing one from the archetype rules would not be a
        rebuild OF this document — it would be a different view wearing its id."""
        stub_templates()
        created = views_handler(
            _event(
                "POST",
                "/entity-views",
                body={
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
                        }
                    ],
                },
            ),
            lambda_context,
        )
        assert created["statusCode"] == 201, created["body"]

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 409
        error = _error(response)
        assert error["code"] == "ENTITYVIEW-042"
        assert error["details"]["generationProvenance"] == "blank"
        assert error["details"]["reason"] == "no-recipe"

    def test_a_recipe_whose_ANSWERS_are_gone_is_its_own_refusal(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """A draft written before this story, or one whose answers an editor save dropped. The
        remedy is a fresh wizard run, and an author told "this view cannot be rebuilt" would have
        no way to guess that."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        _mutate_draft(lambda row: row.pop("generation_answers", None))

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 409
        error = _error(response)
        assert error["details"]["reason"] == "answers-unavailable"
        assert error["details"]["remedy"] == "run-wizard"

    def test_an_unknown_entity_type_is_refused_BEFORE_the_model_is_paid_for(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """The rebuild reads the draft anyway, so the type check is nearly free here — and
        without it a type this service will refuse costs up to three model invocations and then
        answers ENTITYVIEW-002, a refusal no model could have avoided."""
        stub_templates()
        models = stub_models(_model_answer({"schemaVersion": "1"}))

        response = views_handler(
            _event(
                "POST",
                "/entity-views/nonesuch/rebuild",
                path_params={"entity_type_id": "nonesuch"},
            ),
            lambda_context,
        )

        assert response["statusCode"] in (422, 503)
        assert _error(response)["code"] in ("ENTITYVIEW-002", "ENTITYVIEW-038")
        assert models.count == 0

    def test_a_type_with_no_view_at_all_is_a_404_not_a_409(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """ "Nothing to rebuild" and "this view has no recipe" are different answers with
        different remedies — create a view, versus run a wizard."""
        stub_templates()

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 404
        assert _error(response)["code"] == "ENTITYVIEW-006"

    def test_a_published_view_with_no_draft_rebuilds_from_the_ACTIVE_body(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The ordinary steady state: published, nothing open. The recipe rides on the version
        row through `build_version_row`'s lineage passthrough."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                body={"revision": INITIAL_REVISION},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:publish",
            ),
            lambda_context,
        )
        assert _views_repo().get_draft(_TENANT_A, "person") is None

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 201, response["body"]
        assert _data(response)["comparedAgainst"] == "active"


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------


class TestTheComparison:
    def test_an_unchanged_schema_produces_an_IDENTICAL_candidate_and_says_so(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)

        data = _data(views_handler(_rebuild(), lambda_context))

        assert data["identical"] is True
        assert data["diff"]["entries"] == []

    def test_the_diff_is_RECOMPUTED_on_every_read(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """An author who rebuilds, edits their draft, and comes back must see the difference
        from the draft as it is NOW. A stored diff would show them the comparison they were
        offered before their own edit and call it current."""
        stub_templates()
        seeded = _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)
        assert _data(views_handler(_rebuild("GET"), lambda_context))["identical"] is True

        edited = dict(seeded["definition"])
        edited["sections"] = [edited["sections"][0]]
        saved = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": INITIAL_REVISION, "definition": edited},
                path_params={"entity_type_id": "person"},
                permissions=_CREATE_UPDATE,
            ),
            lambda_context,
        )
        assert saved["statusCode"] == 200, saved["body"]

        data = _data(views_handler(_rebuild("GET"), lambda_context))

        assert data["identical"] is False
        assert data["diff"]["entries"]


# ---------------------------------------------------------------------------
# Accept is "the author acts"
# ---------------------------------------------------------------------------


class TestAccept:
    def test_accepting_promotes_the_candidate_into_the_draft_and_consumes_it(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        stub_templates()
        seeded = _seed_ai_draft(views_handler, lambda_context, stub_models)
        rebuilt = dict(seeded["definition"], arrangement="rail")
        stub_models(_model_answer(rebuilt))
        views_handler(_rebuild(), lambda_context)

        response = views_handler(
            _rebuild(
                "POST",
                suffix="/accept",
                body={"revision": INITIAL_REVISION},
                permissions=_CREATE_UPDATE,
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200, response["body"]
        draft = _views_repo().get_draft(_TENANT_A, "person")
        assert draft["definition"]["arrangement"] == "rail"
        # Consumed: leaving it would make the surface offer a rebuild identical to the draft it
        # just became.
        assert _views_repo().get_rebuild(_TENANT_A, "person") is None

    def test_the_promoted_draft_carries_the_CANDIDATE_lineage_not_the_old_one(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        """A promoted rebuild IS how this draft came to exist. Reading the replaced draft's
        provenance would credit the document to the run that produced the thing it overwrote."""
        stub_templates()
        seeded = _seed_ai_draft(views_handler, lambda_context, stub_models)
        assert (
            _views_repo().get_draft(_TENANT_A, "person")["generation_record"]["outcome"]
            == "model-unavailable"
        )
        stub_models(_model_answer(dict(seeded["definition"], arrangement="rail")))
        views_handler(_rebuild(), lambda_context)

        views_handler(
            _rebuild(
                "POST",
                suffix="/accept",
                body={"revision": INITIAL_REVISION},
                permissions=_CREATE_UPDATE,
            ),
            lambda_context,
        )

        draft = _views_repo().get_draft(_TENANT_A, "person")
        assert draft["generation_provenance"] == "ai"
        assert draft["generation_record"]["outcome"] == "generated"

    def test_the_promoted_draft_KEEPS_the_answers_so_the_next_rebuild_still_works(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Dropping them here would make a rebuild a one-shot."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)
        views_handler(
            _rebuild(
                "POST",
                suffix="/accept",
                body={"revision": INITIAL_REVISION},
                permissions=_CREATE_UPDATE,
            ),
            lambda_context,
        )

        second = views_handler(_rebuild(), lambda_context)

        assert second["statusCode"] == 201, second["body"]

    def test_the_recipe_survives_an_accept_with_NO_draft_open(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The ordinary rebuild-after-publish path, and the one this property was broken on.

        The accept used to recover the recipe from the draft it was REPLACING, which is right
        whenever a draft is open and silently wrong when one is not — publishing deletes the
        draft. So the promoted draft carried no answers and the author's very next rebuild was
        refused with "run the wizard again", whose remedy is discarding the view they had just
        rebuilt. The recipe now travels on the CANDIDATE.

        The sibling row above seeds a draft first, so it only ever exercised the branch where the
        property already held.
        """
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                body={"revision": INITIAL_REVISION},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:publish",
            ),
            lambda_context,
        )
        assert _views_repo().get_draft(_TENANT_A, "person") is None
        views_handler(_rebuild(), lambda_context)

        accepted = views_handler(
            _rebuild("POST", suffix="/accept", permissions=_CREATE), lambda_context
        )
        assert accepted["statusCode"] == 200, accepted["body"]

        assert _views_repo().get_draft(_TENANT_A, "person")["generation_answers"]
        again = views_handler(_rebuild(), lambda_context)
        assert again["statusCode"] == 201, again["body"]

    def test_a_revisionless_accept_over_a_LIVE_draft_names_the_revision_to_adopt(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Left to the conditional write, this produced an `attribute_not_exists` failure reported
        as ENTITYVIEW-004 "a draft already exists" — safe (nothing was overwritten) and useless:
        the author is told about a collision when what they need is the token to re-read.
        """
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)

        response = views_handler(
            _rebuild("POST", suffix="/accept", permissions=_CREATE_UPDATE), lambda_context
        )

        assert response["statusCode"] == 409
        error = _error(response)
        assert error["code"] == "ENTITYVIEW-003"
        assert error["details"]["currentRevision"] == INITIAL_REVISION
        # The candidate survives, so the author can re-read and retry.
        assert _views_repo().get_rebuild(_TENANT_A, "person") is not None

    def test_a_revision_sent_with_NO_draft_is_refused_rather_than_ignored(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """It names a row that does not exist. Honouring it would be running an occ check against
        nothing and calling the result protection — and the client that sent it believes there is
        a draft, which is itself the divergence worth reporting."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                body={"revision": INITIAL_REVISION},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:publish",
            ),
            lambda_context,
        )
        views_handler(_rebuild(), lambda_context)

        response = views_handler(
            _rebuild("POST", suffix="/accept", body={"revision": 99}, permissions=_CREATE),
            lambda_context,
        )

        assert response["statusCode"] == 409
        assert _error(response)["code"] == "ENTITYVIEW-003"
        assert _views_repo().get_draft(_TENANT_A, "person") is None

    def test_a_STALE_revision_is_refused_rather_than_overwriting_a_save(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The whole hazard of a candidate generated before an editor save."""
        stub_templates()
        seeded = _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)
        views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": INITIAL_REVISION, "definition": seeded["definition"]},
                path_params={"entity_type_id": "person"},
                permissions=_CREATE_UPDATE,
            ),
            lambda_context,
        )

        response = views_handler(
            _rebuild(
                "POST",
                suffix="/accept",
                body={"revision": INITIAL_REVISION},
                permissions=_CREATE_UPDATE,
            ),
            lambda_context,
        )

        assert response["statusCode"] == 409
        # And the candidate SURVIVES a refused accept, so the author can re-read and retry.
        assert _views_repo().get_rebuild(_TENANT_A, "person") is not None

    def test_accepting_over_an_existing_draft_needs_UPDATE_on_top_of_create(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """An author who may create views but not edit them must not overwrite someone else's
        draft through this door. Checked in the handler because a coarse route permission cannot
        see whether there is a draft to overwrite."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)

        response = views_handler(
            _rebuild(
                "POST", suffix="/accept", body={"revision": INITIAL_REVISION}, permissions=_CREATE
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403
        assert _error(response)["code"] == "ENTITYVIEW-009"
        assert _views_repo().get_rebuild(_TENANT_A, "person") is not None

    def test_accepting_with_NO_draft_needs_only_create(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The ordinary first-rebuild-after-publish case. Gating the route on :update would lock
        out an author who may create a view and has none open."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                body={"revision": INITIAL_REVISION},
                path_params={"entity_type_id": "person"},
                permissions="entity-views:create,entity-views:publish",
            ),
            lambda_context,
        )
        views_handler(_rebuild(), lambda_context)

        response = views_handler(
            _rebuild("POST", suffix="/accept", permissions=_CREATE), lambda_context
        )

        assert response["statusCode"] == 200, response["body"]
        assert _views_repo().get_draft(_TENANT_A, "person") is not None


# ---------------------------------------------------------------------------
# Read and discard
# ---------------------------------------------------------------------------


class TestReadAndDiscard:
    def test_a_missing_candidate_is_its_OWN_404(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Distinct from "no view" (006) and "no saved wizard answers" (037): three absences,
        three remedies, and a client with only the envelope would offer the wrong one."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)

        response = views_handler(_rebuild("GET"), lambda_context)

        assert response["statusCode"] == 404
        assert _error(response)["code"] == "ENTITYVIEW-043"

    def test_discarding_destroys_only_the_candidate(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        before = _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)

        response = views_handler(_rebuild("DELETE"), lambda_context)

        assert response["statusCode"] == 204
        assert _views_repo().get_rebuild(_TENANT_A, "person") is None
        assert _views_repo().get_draft(_TENANT_A, "person")["definition"] == before["definition"]

    def test_discarding_needs_only_create(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """ "I looked and I do not want it" must not need a lifecycle-destructive capability."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)

        response = views_handler(_rebuild("DELETE", permissions=_CREATE), lambda_context)

        assert response["statusCode"] == 204

    def test_a_SECOND_rebuild_replaces_the_first_without_a_409(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """A rebuild is a fresh answer about the CURRENT schema, so the newest is always the one
        the author wants. Refusing with "a rebuild already exists" would make them delete
        something they have no reason to keep."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 201, response["body"]

    def test_every_route_refuses_without_create(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        stub_templates()
        for method, suffix in [
            ("POST", ""),
            ("GET", ""),
            ("DELETE", ""),
            ("POST", "/accept"),
        ]:
            response = views_handler(
                _rebuild(method, suffix=suffix, permissions="entity-views:read"), lambda_context
            )
            assert response["statusCode"] == 403, (method, suffix, response["body"])


# ---------------------------------------------------------------------------
# Section subtrees stay addressable
# ---------------------------------------------------------------------------


class TestSectionsStayAddressable:
    def test_a_rebuild_PRESERVES_the_section_ids_it_still_produces(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Section subtrees remain addressable by stable ids, keeping future per-section
        regeneration possible without a schema break. A rebuild that renumbered its sections
        would make per-section regeneration impossible to target, and would break any author
        annotation keyed on an id."""
        stub_templates()
        seeded = _seed_wizard_draft(views_handler, lambda_context)
        before = [section["id"] for section in seeded["definition"]["sections"]]

        data = _data(views_handler(_rebuild(), lambda_context))

        assert [section["id"] for section in data["definition"]["sections"]] == before

    def test_every_section_id_is_unique_within_the_candidate(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """Addressable means UNIQUELY addressable. Duplicated ids would make a per-section
        target ambiguous, which is a schema-level break dressed as a content bug."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)

        data = _data(views_handler(_rebuild(), lambda_context))

        ids = [section["id"] for section in data["definition"]["sections"]]
        assert ids
        assert len(set(ids)) == len(ids)


class TestDuplicateSectionIdsCannotShip:
    """other half, and the one that was an instruction with nothing behind it.

    "Section subtrees remain addressable by stable IDs" is only true if the ids are UNIQUE, and
    prompt rule 7 asking a model for unique ids is not enforcement. ENTITYVIEW-044 is; these rows
    prove it reaches both the generation loop (so the model gets one repair to fix it) and the
    write gate (so a candidate carrying duplicates cannot be stored or accepted).
    """

    def test_a_generated_document_with_duplicate_ids_FALLS_BACK(
        self, tables, views_handler, lambda_context, stub_templates, stub_models
    ):
        stub_templates()
        seeded = _seed_ai_draft(views_handler, lambda_context, stub_models)
        duplicated = dict(seeded["definition"])
        duplicated["sections"] = [
            dict(duplicated["sections"][0]),
            dict(duplicated["sections"][0]),
        ]
        models = stub_models(_model_answer(duplicated), _model_answer(duplicated))

        response = views_handler(_rebuild(), lambda_context)

        assert response["statusCode"] == 201, response["body"]
        data = _data(response)
        assert data["generation"]["outcome"] == "fell-back-invalid"
        assert "ENTITYVIEW-044" in [f["code"] for f in data["generation"]["residualFindings"]]
        # The model got its one repair on a finding that names the rule, rather than the document
        # being stored and the ambiguity discovered by whatever tried to address a section.
        assert models.count == 2

    def test_the_stored_candidate_has_unique_ids(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The property actually asks for, read off the row rather than off a response."""
        stub_templates()
        _seed_wizard_draft(views_handler, lambda_context)
        views_handler(_rebuild(), lambda_context)

        sections = _views_repo().get_rebuild(_TENANT_A, "person")["definition"]["sections"]
        ids = [section["id"] for section in sections]

        assert ids
        assert len(set(ids)) == len(ids)

    def test_the_ids_a_rebuild_PRESERVES_are_the_ones_it_was_addressed_by(
        self, tables, views_handler, lambda_context, stub_templates
    ):
        """The forward-compatibility clause: a rebuild that renumbered its sections would make a
        future per-section regeneration impossible to target, and would break any author
        annotation keyed on an id. Asserted against the SOURCE document's ids, not against a
        hard-coded list — a fixture list would keep passing if both sides changed together.
        """
        stub_templates()
        seeded = _seed_wizard_draft(views_handler, lambda_context)
        before = [section["id"] for section in seeded["definition"]["sections"]]

        views_handler(_rebuild(), lambda_context)
        after = [
            section["id"]
            for section in _views_repo().get_rebuild(_TENANT_A, "person")["definition"]["sections"]
        ]

        assert after == before
