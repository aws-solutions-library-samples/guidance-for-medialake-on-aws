"""``POST /entities/import/omc`` end to end through the handler, over an in-memory table.

The repository is a fake with the real repository's semantics where they matter here
(conditional creates, the dual-keyed relationship rows, live counts), shared by every
module the import reaches — the import route, the mint path and the linker — so the
test exercises the same id derivation, convergence and validation a request does.

The tenant's contracts are read from the SHIPPED template bodies, so the test cannot
pass against a contract the package does not actually publish.

"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import api.handler  # noqa: F401 — triggers route registration
import pytest
from infra.repositories import SYSTEM_TENANT_ID

REPO_ROOT = Path(__file__).resolve().parents[5]
FIXTURE = REPO_ROOT / "qa" / "fixtures" / "omc-example" / "example-feature.omc.json"
TEMPLATE_SCHEMAS = REPO_ROOT / "extensions" / "templates" / "resources" / "schemas"

TENANT = "tenant-1"
V = "https://movielabs.com/omc/json/schema/v2.8"

#: The contracts the OMC narrative package publishes and the import maps onto.
PACKAGE_CONTRACTS = (
    "features-character",
    "set-in",
    "part-of-production",
    "represents",
    "uses-location",
    # 1.1.0
    "features-object",
    "features-wardrobe",
    "wardrobe-for",
    "needed-by",
)
PACKAGE_TYPES = (
    "feature",
    "narrative-scene",
    "production-scene",
    "shoot-day",
    "narrative-object",
    "narrative-wardrobe",
)
SYSTEM_TYPES = ("person", "location", "character", "narrative-location", "production-location")


class FakeRepository:
    """The slice of ``EntityRepository`` the import reaches, held in memory."""

    def __init__(self) -> None:
        self.entities: dict[tuple[str, str], dict] = {}
        self.relationships: dict[tuple[str, str, str], dict] = {}
        self.entity_type_rows: dict[str, list[dict]] = {}
        self.relationship_type_rows: dict[str, list[dict]] = {}
        self.published: list = []

    def get(self, tenant_id, entity_id):
        item = self.entities.get((tenant_id, entity_id))
        return dict(item) if item else None

    def get_many(self, tenant_id, entity_ids):
        return {
            entity_id: dict(self.entities[(tenant_id, entity_id)])
            for entity_id in entity_ids
            if (tenant_id, entity_id) in self.entities
        }

    def create(self, item, *, ctx=None, if_absent=False, event_for=None):
        key = (item["tenant_id"], item["entity_id"])
        if if_absent and key in self.entities:
            return None
        self.entities[key] = dict(item)
        if event_for is not None:
            self.published.append(event_for(dict(item)))
        return dict(item)

    def list_entity_types(self, tenant_id):
        return list(self.entity_type_rows.get(tenant_id, []))

    def list_relationship_types(self, tenant_id):
        return list(self.relationship_type_rows.get(tenant_id, []))

    def get_relationship(self, tenant_id, partition_id, relationship_id):
        # Read from the target's partition, as the linker's replay check does.
        for (tenant, _source, rel_id), row in self.relationships.items():
            if (
                tenant == tenant_id
                and rel_id == relationship_id
                and row["target_id"] == partition_id
            ):
                return dict(row)
        return None

    def count_relationships_of_type(self, tenant_id, entity_id, relationship_type, *, as_source):
        end = "source_id" if as_source else "target_id"
        return sum(
            1
            for (tenant, _source, _rel), row in self.relationships.items()
            if tenant == tenant_id
            and row["relationship_type"] == relationship_type
            and row[end] == entity_id
        )

    def create_relationship(
        self,
        tenant_id,
        *,
        relationship_id,
        relationship_type,
        source_id,
        source_type,
        target_id,
        target_type,
        metadata,
        ctx=None,
        provenance=None,
        if_absent=False,
        event_for=None,
    ):
        key = (tenant_id, source_id, relationship_id)
        if if_absent and key in self.relationships:
            return None
        row = {
            "relationship_id": relationship_id,
            "relationship_type": relationship_type,
            "source_id": source_id,
            "source_type": source_type,
            "target_id": target_id,
            "target_type": target_type,
            "metadata": dict(metadata or {}),
            "created_by": ctx.actor_id if ctx is not None else None,
            "provenance": provenance,
        }
        self.relationships[key] = row
        if event_for is not None:
            self.published.append(event_for(dict(row)))
        return dict(row)

    # --- test helpers -------------------------------------------------------

    def by_name(self, name):
        return next(item for item in self.entities.values() if item["name"] == name)

    def links(self, relationship_type=None):
        return [
            row
            for row in self.relationships.values()
            if relationship_type is None or row["relationship_type"] == relationship_type
        ]


def _latest_bodies() -> dict[str, dict]:
    latest: dict[str, tuple[tuple[int, ...], dict]] = {}
    for body_path in TEMPLATE_SCHEMAS.glob("*-relationship-type/*/body.json"):
        body = json.loads(body_path.read_text(encoding="utf-8"))
        slug = body["namespace"].split(".", 1)[1]
        version = tuple(int(part) for part in body_path.parent.name.split("."))
        if slug not in latest or version > latest[slug][0]:
            latest[slug] = (version, body)
    return {slug: body for slug, (_version, body) in latest.items()}


def _contract_row(slug: str, body: dict) -> dict:
    relationship = body["relationship"]
    return {
        "relationship_type_id": slug,
        "display_name": body["displayName"],
        "source_types": relationship["sourceTypes"],
        "target_types": relationship["targetTypes"],
        "cardinality": relationship["cardinality"],
        "allow_circular": relationship.get("allowCircular", False),
        "hierarchy": relationship.get("hierarchy", False),
        "endpoint_pairs": [
            {"source": p["source"], "target": p["target"], "edge_values": p.get("edgeValues") or {}}
            for p in relationship.get("endpointPairs") or []
        ],
        "origin": "tenant",
        "status": "active",
    }


#: The seeded system contract (the catalog block ``relationship.depicts``), with the pairs that stamp
#: ``depictionType``.
DEPICTS_ROW = {
    "relationship_type_id": "depicts",
    "display_name": "Depicts",
    "source_types": ["production-location", "person", "asset"],
    "target_types": ["narrative-location", "character"],
    "cardinality": "many_to_many",
    "allow_circular": False,
    "endpoint_pairs": [
        {
            "source": "production-location",
            "target": "narrative-location",
            "edge_values": {"depictionType": "depiction"},
        },
        {"source": "person", "target": "character", "edge_values": {"depictionType": "portrayal"}},
        {"source": "asset", "target": "character", "edge_values": {"depictionType": "portrayal"}},
    ],
    "origin": "system",
    "status": "active",
}


def _type_row(type_id: str, origin: str) -> dict:
    return {
        "entity_type_id": type_id,
        "display_name": type_id,
        "origin": origin,
        "status": "active",
    }


@pytest.fixture
def repo():
    fake = FakeRepository()
    fake.entity_type_rows[SYSTEM_TENANT_ID] = [_type_row(t, "system") for t in SYSTEM_TYPES]
    fake.relationship_type_rows[SYSTEM_TENANT_ID] = [DEPICTS_ROW]
    return fake


@pytest.fixture
def package(repo):
    """The tenant has installed the OMC narrative package."""
    bodies = _latest_bodies()
    repo.entity_type_rows[TENANT] = [_type_row(t, "tenant") for t in PACKAGE_TYPES]
    repo.relationship_type_rows[TENANT] = [_contract_row(s, bodies[s]) for s in PACKAGE_CONTRACTS]
    return repo


@pytest.fixture
def ctx():
    return SimpleNamespace(
        tenant_id=TENANT,
        user_id="user-1",
        principal_type="user",
        principal_id="",
        has_permission=lambda permission: True,
    )


@pytest.fixture
def published(repo):
    return repo.published


@pytest.fixture(autouse=True)
def _wired(monkeypatch, repo, ctx, published):
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")
    targets = (
        "routes.omc_import._repository",
        "routes.create_entity._repository",
        "routes.relationship_linker._repository",
        "routes.list_entity_types._repository",
    )
    with (
        patch(targets[0], repo),
        patch(targets[1], repo),
        patch(targets[2], repo),
        patch(targets[3], repo),
        patch("routes.omc_import.get_current_context", return_value=ctx),
        patch("routes.relationship_linker.get_current_context", return_value=ctx),
    ):
        yield


def _post(lambda_context, body, query=None, *, raw=None):
    from api.handler import handler

    event = {
        "httpMethod": "POST",
        "path": "/entities/import/omc",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": TENANT, "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": raw if raw is not None else json.dumps(body),
        "isBase64Encoded": False,
    }
    response = handler(event, lambda_context)
    return response["statusCode"], json.loads(response["body"])


def _fixture() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _ref(value: str) -> dict:
    return {"identifier": [{"identifierScope": "example-studio", "identifierValue": value}]}


class TestDryRun:
    def test_reports_the_plan_and_writes_nothing(self, lambda_context, package, published):
        status, body = _post(lambda_context, _fixture(), {"dryRun": "true"})
        assert status == 200
        report = body["data"]
        assert report["dryRun"] is True
        assert report["complete"] is True
        assert report["summary"]["entities"] == {"create": 27}
        assert report["summary"]["links"] == {"create": 36}
        assert report["unmapped"][0] == {"what": "CreativeWork.contributor.Participant", "count": 5}
        assert package.entities == {} and package.relationships == {}
        assert published == []

    def test_the_ids_it_reports_are_the_ids_the_write_mints(self, lambda_context, package):
        _status, dry = _post(lambda_context, _fixture(), {"dryRun": "true"})
        _status, wrote = _post(lambda_context, _fixture())
        ids = lambda report: {e["identifier"]["value"]: e["entityId"] for e in report["entities"]}  # noqa: E731
        assert ids(dry["data"]) == ids(wrote["data"])


class TestImport:
    def test_writes_every_entity_and_link_once_with_events(
        self, lambda_context, package, published
    ):
        status, body = _post(lambda_context, _fixture())
        assert status == 200
        report = body["data"]
        assert report["summary"]["entities"] == {"created": 27}
        assert report["summary"]["links"] == {"created": 36}
        assert len(package.entities) == 27
        assert len(package.relationships) == 36
        assert [type(e).__name__ for e in published].count("EntityCreated") == 27
        assert [type(e).__name__ for e in published].count("RelationshipCreated") == 36

    def test_imported_entities_say_where_they_came_from(self, lambda_context, package):
        _post(lambda_context, _fixture())
        house = package.by_name("Lantern Family House")
        assert house["entity_type_id"] == "narrative-location"
        # Nobody typed these values in: the auditor's question origin answers.
        assert house["origin"] == "import"
        assert house["mint_key"] == "omc:example-studio:nloc/lantern-house"
        assert house["external_ids"] == {"example-studio": "nloc/lantern-house"}
        assert house["metadata"]["scriptName"] == "Lantern Family House"

    def test_the_story_place_is_depicted_by_both_real_places(self, lambda_context, package):
        _post(lambda_context, _fixture())
        house = package.by_name("Lantern Family House")["entity_id"]
        depictions = {
            (
                package.entities[(TENANT, row["source_id"])]["name"],
                row["metadata"]["depictionType"],
                row["metadata"]["description"],
            )
            for row in package.links("depicts")
            if row["target_id"] == house
        }
        # The platform stamps depictionType from the pair.
        assert depictions == {
            ("Maple Street House Exterior", "depiction", "house exterior and driveway"),
            ("Example Stage 12", "depiction", "kitchen interior set"),
        }
        portrayal = next(
            row
            for row in package.links("depicts")
            if package.entities[(TENANT, row["target_id"])]["name"] == "Ada Lantern"
        )
        assert portrayal["metadata"]["depictionType"] == "portrayal"
        assert package.entities[(TENANT, portrayal["source_id"])]["entity_type_id"] == "person"

    def test_reimporting_converges_and_writes_nothing(self, lambda_context, package, published):
        _post(lambda_context, _fixture())
        published.clear()
        _status, body = _post(lambda_context, _fixture())
        assert body["data"]["summary"]["entities"] == {"existing": 27}
        assert body["data"]["summary"]["links"] == {"existing": 36}
        assert len(package.entities) == 27 and len(package.relationships) == 36
        assert published == []

    def test_a_cardinality_refusal_fails_that_link_and_nothing_else(self, lambda_context, package):
        # ``represents`` is many_to_one: a production scene shoots ONE narrative scene.
        payload = [
            {
                "schemaVersion": V,
                "entityType": "NarrativeScene",
                "identifier": _ref("n1")["identifier"],
                "sceneNumber": "1",
            },
            {
                "schemaVersion": V,
                "entityType": "NarrativeScene",
                "identifier": _ref("n2")["identifier"],
                "sceneNumber": "2",
            },
            {
                "schemaVersion": V,
                "entityType": "ProductionScene",
                "identifier": _ref("p1")["identifier"],
                "name": "Both",
                "Context": [{"for": {"NarrativeScene": [_ref("n1"), _ref("n2")]}}],
            },
        ]
        _status, body = _post(lambda_context, payload)
        outcomes = sorted(
            (link["target"]["value"], link["outcome"]) for link in body["data"]["links"]
        )
        assert outcomes == [("n1", "created"), ("n2", "failed")]
        failed = next(link for link in body["data"]["links"] if link["outcome"] == "failed")
        assert failed["reason"].startswith("SCHEMA-024")
        assert body["data"]["summary"]["entities"] == {"created": 3}


class TestTheTenantDecidesWhatLands:
    def test_without_the_package_only_platform_types_and_depicts_land(self, lambda_context, repo):
        _status, body = _post(lambda_context, _fixture())
        report = body["data"]
        assert report["summary"]["entities"] == {"created": 14, "skipped": 13}
        assert report["summary"]["links"] == {"created": 7, "skipped": 29}
        skipped = next(e for e in report["entities"] if e["entityTypeId"] == "feature")
        assert skipped["reason"] == "this tenant does not publish the feature type"
        assert {row["relationship_type"] for row in repo.links()} == {"depicts"}

    def test_a_later_request_links_to_what_an_earlier_one_imported(self, lambda_context, package):
        _post(
            lambda_context,
            [
                {
                    "schemaVersion": V,
                    "entityType": "NarrativeLocation",
                    "identifier": _ref("nl1")["identifier"],
                    "name": "House",
                }
            ],
        )
        _status, body = _post(
            lambda_context,
            [
                {
                    "schemaVersion": V,
                    "entityType": "NarrativeScene",
                    "identifier": _ref("ns1")["identifier"],
                    "sceneNumber": "1",
                    "Context": [{"features": {"NarrativeLocation": [_ref("nl1")]}}],
                }
            ],
        )
        report = body["data"]
        assert [r["outcome"] for r in report["references"]] == ["resolved"]
        assert [link["outcome"] for link in report["links"]] == ["created"]

    def test_a_reference_found_nowhere_skips_its_link_and_says_why(self, lambda_context, package):
        _status, body = _post(
            lambda_context,
            [
                {
                    "schemaVersion": V,
                    "entityType": "NarrativeScene",
                    "identifier": _ref("ns1")["identifier"],
                    "sceneNumber": "1",
                    "Context": [{"features": {"NarrativeLocation": [_ref("nowhere")]}}],
                }
            ],
        )
        [link] = body["data"]["links"]
        assert link["outcome"] == "skipped"
        assert link["reason"] == "example-studio:nowhere is not in the payload or in this tenant"

    def test_an_identifier_whose_entity_was_deleted_is_not_resurrected(
        self, lambda_context, package
    ):
        _post(
            lambda_context,
            [
                {
                    "schemaVersion": V,
                    "entityType": "NarrativeLocation",
                    "identifier": _ref("nl1")["identifier"],
                    "name": "House",
                }
            ],
        )
        row = package.by_name("House")
        row["status"] = "deleted"
        _status, body = _post(
            lambda_context,
            [
                {
                    "schemaVersion": V,
                    "entityType": "NarrativeLocation",
                    "identifier": _ref("nl1")["identifier"],
                    "name": "House",
                }
            ],
        )
        [entity] = body["data"]["entities"]
        assert entity["outcome"] == "skipped"
        assert entity["reason"] == "an entity with this identifier was deleted from this tenant"

    def test_a_contradicting_depiction_type_is_reported_and_the_pairs_value_written(
        self, lambda_context, package
    ):
        payload = [
            {
                "schemaVersion": V,
                "entityType": "NarrativeLocation",
                "identifier": _ref("nl1")["identifier"],
                "name": "House",
                "Depiction": [{"depictionType": "portrayal", "Depicter": _ref("loc1")}],
            },
            {
                "schemaVersion": V,
                "entityType": "ProductionLocation",
                "identifier": _ref("loc1")["identifier"],
                "name": "Street",
            },
        ]
        _status, body = _post(lambda_context, payload)
        [link] = body["data"]["links"]
        assert link["outcome"] == "created"
        assert (
            "a production-location → narrative-location depiction is a 'depiction'"
            in link["warnings"][0]
        )
        assert package.links("depicts")[0]["metadata"]["depictionType"] == "depiction"

    @staticmethod
    def _scenes_of(production: str) -> list[dict]:
        """A creative work named by its Media Lake id, with one scene it has."""
        return [
            {
                "schemaVersion": V,
                "entityType": "CreativeWork",
                "identifier": [{"identifierScope": "medialake", "identifierValue": production}],
                "Context": [{"has": {"NarrativeScene": [_ref("ns1")]}}],
            },
            {
                "schemaVersion": V,
                "entityType": "NarrativeScene",
                "identifier": _ref("ns1")["identifier"],
                "sceneNumber": "1",
            },
        ]

    def test_an_existing_entity_is_named_by_its_id_in_the_medialake_scope(
        self, lambda_context, package
    ):
        package.entities[(TENANT, "entity-curated")] = {
            "tenant_id": TENANT,
            "entity_id": "entity-curated",
            "entity_type_id": "feature",
            "name": "Curated Feature",
            "status": "active",
        }
        _status, body = _post(lambda_context, self._scenes_of("entity-curated"))
        report = body["data"]
        work = next(e for e in report["entities"] if e["omcClass"] == "CreativeWork")
        assert (work["outcome"], work["entityId"]) == ("existing", "entity-curated")
        [link] = report["links"]
        assert (link["relationshipType"], link["outcome"]) == ("part-of-production", "created")
        assert link["targetEntityId"] == "entity-curated"

    def test_a_medialake_id_that_names_nothing_is_never_minted(self, lambda_context, package):
        _status, body = _post(lambda_context, self._scenes_of("entity-missing"))
        report = body["data"]
        work = next(e for e in report["entities"] if e["omcClass"] == "CreativeWork")
        assert work["outcome"] == "skipped"
        assert work["reason"] == "no live entity entity-missing in this tenant"
        assert [link["outcome"] for link in report["links"]] == ["skipped"]
        assert not any(row["entity_type_id"] == "feature" for row in package.entities.values())


class TestRequestRules:
    def test_linking_needs_entities_link(self, lambda_context, package, ctx):
        ctx.has_permission = lambda permission: permission != "entities:link"
        status, _body = _post(lambda_context, _fixture())
        assert status == 403
        assert package.entities == {}
        # A preview is still allowed: it writes nothing.
        status, _body = _post(lambda_context, _fixture(), {"dryRun": "true"})
        assert status == 200

    @pytest.mark.parametrize(
        ("query", "message"),
        [
            ({"dryrun": "true"}, "unknown query parameter dryrun; the only one is dryRun"),
            ({"dryRun": "yes"}, "dryRun must be true or false, not 'yes'"),
        ],
    )
    def test_a_misspelt_dry_run_is_refused_rather_than_written(
        self, lambda_context, package, query, message
    ):
        status, body = _post(lambda_context, _fixture(), query)
        assert status == 400
        assert message in json.dumps(body)
        assert package.entities == {}

    @pytest.mark.parametrize(
        ("body", "raw"),
        [([], None), ({"not": "omc"}, None), (None, "{not json")],
    )
    def test_a_body_that_is_not_omc_json_is_refused(self, lambda_context, package, body, raw):
        status, _payload = _post(lambda_context, body, raw=raw)
        assert status == 400

    def test_too_many_objects_for_one_request_is_refused(self, lambda_context, package):
        from routes import omc_import

        payload = [
            {
                "schemaVersion": V,
                "entityType": "NarrativeLocation",
                "identifier": _ref(f"nl{i}")["identifier"],
            }
            for i in range(omc_import.MAX_OBJECTS + 1)
        ]
        status, body = _post(lambda_context, payload)
        assert status == 400
        assert "split the payload" in json.dumps(body)

    def test_a_request_out_of_time_reports_what_is_left_and_a_repost_finishes(
        self, lambda_context, package
    ):
        with patch("routes.omc_import.TIME_BUDGET_SECONDS", -1.0):
            _status, body = _post(lambda_context, _fixture())
        report = body["data"]
        assert report["complete"] is False
        assert report["summary"]["entities"] == {"notAttempted": 27}
        # A link whose ends ran out of time is itself not attempted, not skipped.
        assert report["summary"]["links"] == {"notAttempted": 36}
        assert package.entities == {}
        _status, body = _post(lambda_context, _fixture())
        assert body["data"]["complete"] is True
        assert body["data"]["summary"]["links"] == {"created": 36}
