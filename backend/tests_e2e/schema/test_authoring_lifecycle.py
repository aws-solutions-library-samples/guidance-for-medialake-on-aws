"""E2E: author → publish → capabilities/search reflect it → deprecate → archive.

Covers the PRD's end-to-end verification seeds (addendum):
  * ``editable`` / ``sortable`` flow through to the resolved contract
  * match strategies + ``defaultKeyPolicy``
  * presentation block on an entity type
  * the authored type + its keys appear in the capabilities document
  * ``filterable`` drives the search facet surface; a flag flip changes it
  * deprecate(gracePeriodDays=0) reaches ``archived`` with no human action
  * reverse adjacency (composes) answers the impact route without GSI3

The projections are event-driven, so every cross-service assertion polls.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e

PROJECTION_TIMEOUT = 240.0


@pytest.fixture(scope="module")
def authored_entity_type(helpers, run_token) -> dict:
    """Publish a tenant entity type carrying every capability facet under test."""
    type_name = f"e2eWidget{run_token}"
    created = helpers.create_schema(
        "entity-types",
        {
            "name": type_name,
            "displayName": f"E2E Widget {run_token}",
            "description": "Authored by the schema-service e2e suite.",
            "fields": [
                {
                    "name": "name",
                    "displayName": "Name",
                    "type": "string",
                    "searchable": True,
                    "editable": True,
                    "sortable": True,
                    "matchStrategies": ["exact", "prefix"],
                },
                {
                    "name": "internalProjectCode",
                    "displayName": "Internal Project Code",
                    "type": "string",
                    "editable": True,
                    "filterable": True,
                    "sortable": True,
                    "matchStrategies": ["exact", "prefix"],
                },
                {
                    "name": "ingestChecksum",
                    "displayName": "Ingest Checksum",
                    "type": "string",
                    "systemDefined": True,
                },
            ],
            "presentation": {
                "icon": "box",
                "color": "teal",
                "pluralDisplayName": f"E2E Widgets {run_token}",
                "titleField": "name",
                "subtitleField": "internalProjectCode",
                "listColumns": ["name", "internalProjectCode"],
                "facetOrder": ["internalProjectCode"],
            },
            "defaultKeyPolicy": ["internalProjectCode", "name"],
        },
    )
    schema_id = created["schemaId"]
    published = helpers.publish("entity-types", schema_id)
    return {"typeName": type_name, "schemaId": schema_id, "published": published}


class TestAuthoredCapabilityFacets:
    def test_publish_returns_compiled_schema_and_content_hash(self, authored_entity_type):
        published = authored_entity_type["published"]
        assert published.get("versionStatus") == "published"
        assert published.get("compiledSchema"), "publish returned no compiled schema"
        assert published.get("contentHash"), "publish returned no content hash"

    def test_resolved_contract_carries_capability_facets(self, api, authored_entity_type):
        """Editable/sortable/matchStrategies ride the resolved artifact.

        The artifact is a compiled JSON Schema, so the facets ride the
        ``x-medialake-capabilities`` extension keyed by field name — there is no
        flat ``data.fields[]`` on this response.
        """
        schema_id = authored_entity_type["schemaId"]
        payload = api.get(f"schemas/entity-types/{schema_id}/resolve?major=0", expected=(200,))
        compiled = (payload.get("data") or {}).get("compiledSchema") or {}
        fields = compiled.get("x-medialake-capabilities") or {}
        assert fields, f"resolve carried no capability facets: {payload}"

        code = fields["internalProjectCode"]
        assert code["editable"] is True
        assert code["filterable"] is True
        assert code["sortable"] is True
        assert set(code["matchStrategies"]) == {"exact", "prefix"}

        # A systemDefined field is non-editable by floor, even though
        # the create payload never mentioned `editable`.
        assert fields["ingestChecksum"]["editable"] is False

    def test_type_appears_in_capabilities_document(self, helpers, authored_entity_type):
        """The authored type + its keys reach the contract."""
        type_name = authored_entity_type["typeName"]

        def probe():
            doc = helpers.capabilities().get("data") or {}
            return (doc.get("resolvableTypes") or {}).get(type_name)

        entry = helpers.wait_for(
            probe,
            timeout=PROJECTION_TIMEOUT,
            interval=6.0,
            desc=f"{type_name} in the capabilities document",
        )

        assert entry["kind"] == "entityType"
        assert entry["displayField"] == "name"
        assert entry["defaultKeyPolicy"] == ["internalProjectCode", "name"]
        assert entry["resolver"]["service"] == "entity"

        keys = entry["keys"]
        code = keys["internalProjectCode"]
        assert code["editable"] is True
        assert code["filterable"] is True
        assert code["sortable"] is True
        assert set(code["match"]) == {"exact", "prefix"}
        assert keys["ingestChecksum"]["editable"] is False


class TestFlagFlipChangesTheSearchSurface:
    """A flag flip + re-publish provably changes exposure."""

    def test_filterable_field_is_exposed_then_withdrawn(self, api, helpers, run_token):
        type_name = f"e2eFacet{run_token}"
        created = helpers.create_schema(
            "entity-types",
            {
                "name": type_name,
                "displayName": f"E2E Facet {run_token}",
                "fields": [
                    {
                        "name": "region",
                        "displayName": "Region",
                        "type": "enum",
                        "editable": True,
                        "filterable": True,
                    }
                ],
                "presentation": {"titleField": "region"},
            },
        )
        schema_id = created["schemaId"]
        helpers.publish("entity-types", schema_id)

        def filterable_probe(expected: bool):
            def probe():
                doc = helpers.capabilities().get("data") or {}
                entry = (doc.get("resolvableTypes") or {}).get(type_name)
                if not entry:
                    return None
                key = (entry.get("keys") or {}).get("region")
                if not key:
                    return None
                return key.get("filterable") is expected

            return probe

        helpers.wait_for(
            filterable_probe(True),
            timeout=PROJECTION_TIMEOUT,
            interval=6.0,
            desc=f"{type_name}.region filterable=true",
        )

        # Flip filterable off on a new draft, publish, and watch it withdraw.
        helpers.new_draft(
            "entity-types",
            schema_id,
            {
                "fields": [
                    {
                        "name": "region",
                        "displayName": "Region",
                        "type": "enum",
                        "editable": True,
                        "filterable": False,
                    }
                ]
            },
        )
        versions = (
            api.get(f"schemas/entity-types/{schema_id}/versions?status=draft", expected=(200,)).get(
                "data"
            )
            or {}
        )
        draft = (versions.get("items") or [])[0]
        helpers.publish("entity-types", schema_id, draft["version"])

        helpers.wait_for(
            filterable_probe(False),
            timeout=PROJECTION_TIMEOUT,
            interval=6.0,
            desc=f"{type_name}.region filterable=false after re-publish",
        )


class TestCompositionAndImpact:
    """Reverse adjacency is served from the base table (no GSI3)."""

    def test_impact_lists_the_composing_schema(self, api, helpers, run_token):
        base = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eBase{run_token}",
                "displayName": f"E2E Base {run_token}",
                "fields": [{"name": "sharedTag", "displayName": "Shared Tag", "type": "string"}],
            },
        )
        base_id = base["schemaId"]
        helpers.publish("asset-schemas", base_id)

        composer = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eComposer{run_token}",
                "displayName": f"E2E Composer {run_token}",
                "fields": [{"name": "ownField", "displayName": "Own Field", "type": "string"}],
                "composes": [{"schemaId": base_id, "major": 0}],
            },
        )
        composer_id = composer["schemaId"]
        helpers.publish("asset-schemas", composer_id)

        impact = (
            api.get(f"schemas/asset-schemas/{base_id}/impact", expected=(200,)).get("data") or {}
        )
        dependents = {
            d["sourceSchemaId"]: d["relation"] for d in impact.get("dependentSchemas", [])
        }
        assert composer_id in dependents, (
            f"composing schema absent from impact result: {impact.get('dependentSchemas')}"
        )
        assert dependents[composer_id] == "composes"
        assert impact.get("eventuallyConsistent") is True

    def test_composition_resolves_into_the_composer(self, api, helpers, run_token):
        base = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eResolveBase{run_token}",
                "displayName": f"E2E Resolve Base {run_token}",
                "fields": [{"name": "inherited", "displayName": "Inherited", "type": "string"}],
            },
        )
        helpers.publish("asset-schemas", base["schemaId"])

        composer = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eResolveTop{run_token}",
                "displayName": f"E2E Resolve Top {run_token}",
                "fields": [{"name": "own", "displayName": "Own", "type": "string"}],
                "composes": [{"schemaId": base["schemaId"], "major": 0}],
            },
        )
        helpers.publish("asset-schemas", composer["schemaId"])

        resolved = (
            api.get(
                f"schemas/asset-schemas/{composer['schemaId']}/resolve?major=0", expected=(200,)
            ).get("data")
            or {}
        )
        # The resolved contract is the compiled JSON Schema: merged field names
        # are its `properties` keys.
        names = set((resolved.get("compiledSchema") or {}).get("properties") or {})
        assert {"own", "inherited"} <= names, f"composition did not resolve: {sorted(names)}"


class TestDeprecateArchiveLifecycle:
    """GracePeriodDays=0 reaches ``archived`` with no human action."""

    def test_zero_grace_period_archives_immediately(self, api, helpers, run_token):
        created = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eLifecycle{run_token}",
                "displayName": f"E2E Lifecycle {run_token}",
                "fields": [{"name": "someField", "displayName": "Some Field", "type": "string"}],
            },
        )
        schema_id = created["schemaId"]
        helpers.publish("asset-schemas", schema_id)

        result = api.post(
            f"schemas/asset-schemas/{schema_id}/deprecate",
            {"gracePeriodDays": 0},
            expected=(200,),
        )
        data = result.get("data") or {}
        assert data.get("schemaStatus") == "archived", (
            f"grace=0 deprecate did not archive: {data.get('schemaStatus')!r} ({data})"
        )

        fetched = helpers.get_schema("asset-schemas", schema_id)
        assert fetched.get("schemaStatus") == "archived"

    def test_nonzero_grace_period_schedules_and_deprecates(self, api, helpers, run_token):
        """The scheduler one-shot is created (or the call fails loudly)."""
        created = helpers.create_schema(
            "asset-schemas",
            {
                "name": f"e2eGrace{run_token}",
                "displayName": f"E2E Grace {run_token}",
                "fields": [{"name": "someField", "displayName": "Some Field", "type": "string"}],
            },
        )
        schema_id = created["schemaId"]
        helpers.publish("asset-schemas", schema_id)

        result = api.post(
            f"schemas/asset-schemas/{schema_id}/deprecate",
            {"gracePeriodDays": 30},
            expected=(200,),
        )
        data = result.get("data") or {}
        assert data.get("schemaStatus") == "deprecated", data
