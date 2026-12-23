"""Domain-level tests for the capabilities-document assembly.

Pinned scenarios called out by the ticket:

- Strict tenant filtering — tenant A's overrides never appear in tenant B's
  document.
- No-values-in-contract — a schema whose enum field carries
  ``allowedValues`` must not leak them into the doc.
- Deprecated-flagged / archived-dropped lifecycle.
- ETag stability across rebuilds when content is unchanged.
- Resolver-routes map parity between the schema domain mirror and the
  authoritative infra constants (Tech Plan resolver-routing convention).
- Terminology guard — the doc never uses the word "namespace" for
  resolvable types.

"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

from domain.capabilities import (
    GRAMMAR_BLOCK,
    build_capabilities_document,
    compute_document_hash,
)


@dataclass(frozen=True)
class ResolvedField:
    """Test double for one resolved field, as the capabilities port duck-types it.

    The legacy ``domain.resolver.ResolvedField`` was deleted with the V1 model; the
    document builder reads fields by attribute (``getattr``), so any object with these
    attributes serves. Kept local so the test does not depend on a deleted module.
    """

    field_id: str
    name: str
    display_name: str
    field_type: str
    required: bool
    source_schema_id: str
    source_version: str
    system_defined: bool
    order: int
    description: str = ""
    constraints: dict | None = None
    default_value: object = None
    group: str | None = None
    searchable: bool = True
    filterable: bool = False
    editable: bool = True
    sortable: bool = False
    match_strategies: tuple[str, ...] | list[str] = ()
    subtype: str | None = None
    access: dict | None = None
    keyword_eligible: str = "none"
    facet_eligible: bool = False
    inline_filter_eligible: bool = False
    value_suggest_eligible: bool = False
    result_return_eligible: str = "always"
    allowed_operators: tuple[str, ...] | list[str] = ()


# ---------------------------------------------------------------------------
# Fake port — exercises the pure builder without touching DynamoDB.
# ---------------------------------------------------------------------------


class _FakePort:
    """In-memory implementation of :class:`SchemaCapabilitiesPort`.

    Callers pass a list of definition dicts + a ``resolved`` map keyed on
    schema_id → list of ResolvedField. The port serves each request against
    that fixture.
    """

    def __init__(
        self,
        definitions: list[dict[str, Any]],
        resolved: dict[str, list[ResolvedField]] | None = None,
    ) -> None:
        self._definitions = definitions
        self._resolved = resolved or {}

    def list_active_entity_types(self, tenant_id: str) -> list[dict[str, Any]]:
        # Emulate tenant filtering — only records whose tenant_id matches the
        # caller OR carry the SYSTEM sentinel are visible. Every real port
        # implementation must honor this shape.
        return [d for d in self._definitions if d.get("tenant_id") in (tenant_id, "SYSTEM")]

    def resolve_fields(self, schema_id: str, major: int, tenant_id: str) -> list[ResolvedField]:
        return list(self._resolved.get(schema_id, []))


def _rf(
    name: str,
    field_type: str = "string",
    *,
    editable: bool = True,
    searchable: bool = True,
    filterable: bool = False,
    sortable: bool = False,
    system_defined: bool = False,
    match_strategies: tuple[str, ...] = (),
    constraints: dict[str, Any] | None = None,
) -> ResolvedField:
    """Build a ResolvedField with sensible defaults."""
    return ResolvedField(
        field_id=f"fld-{name}",
        name=name,
        display_name=name.capitalize(),
        field_type=field_type,
        required=False,
        source_schema_id="sch-fake",
        source_version="1.0.0",
        system_defined=system_defined,
        order=0,
        constraints=constraints,
        editable=editable,
        searchable=searchable,
        filterable=filterable,
        sortable=sortable,
        match_strategies=match_strategies,
    )


def _person_definition(
    *,
    tenant_id: str,
    schema_id: str,
    presentation: dict[str, Any] | None = None,
    default_key_policy: list[str] | None = None,
    schema_status: str = "active",
    latest_major: int = 1,
) -> dict[str, Any]:
    return {
        "schema_id": schema_id,
        "tenant_id": tenant_id,
        "scope": "entity",
        "grain": "whole",
        "name": "person",
        "display_name": "Person",
        "schema_status": schema_status,
        "active_majors": [latest_major],
        "latest_version_by_major": {latest_major: f"sv-{schema_id}"},
        "presentation": presentation,
        "default_key_policy": default_key_policy or [],
    }


# ---------------------------------------------------------------------------
# Shape + capability tuples
# ---------------------------------------------------------------------------


class TestDocumentShape:
    def test_asset_family_and_grammar_always_present(self) -> None:
        """Every doc lists the built-in ``asset`` resource family + the
        grammar block, even for a tenant with zero authored types."""
        port = _FakePort(definitions=[])
        doc = build_capabilities_document("tenant-a", port)

        assert "resolvableTypes" in doc
        assert "grammar" in doc
        assert doc["grammar"]["sigil"] == "#"
        assert doc["grammar"] == GRAMMAR_BLOCK
        assert "asset" in doc["resolvableTypes"]
        # Asset resolver comes from the constants registry (never invented).
        assert doc["resolvableTypes"]["asset"]["resolver"]["service"] == "search"

    def test_collection_family_dormant(self) -> None:
        """``collection`` is listed with ``dormant=True`` and no resolver."""
        port = _FakePort(definitions=[])
        doc = build_capabilities_document("tenant-a", port)
        coll = doc["resolvableTypes"]["collection"]
        assert coll["dormant"] is True
        assert coll["resolver"] is None

    def test_entity_type_key_tuple_shape(self) -> None:
        """Each entity-type key entry carries the capability tuple
        ``{match, editable, searchable, filterable, sortable, type}``."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                presentation={"title_field": "name", "plural_display_name": "People"},
                default_key_policy=["name", "id"],
            )
        ]
        resolved = {
            "sch-a-person": [
                _rf(
                    "name",
                    "string",
                    filterable=True,
                    sortable=True,
                    match_strategies=("exact", "prefix"),
                ),
                _rf(
                    "role",
                    "enum",
                    filterable=True,
                    match_strategies=("exact",),
                    constraints={"allowedValues": ["actor", "director"]},
                ),
            ]
        }
        port = _FakePort(definitions, resolved)
        doc = build_capabilities_document("tenant-a", port)

        person = doc["resolvableTypes"]["person"]
        assert person["kind"] == "entityType"
        assert person["displayField"] == "name"
        assert person["pluralDisplayName"] == "People"
        assert person["defaultKeyPolicy"] == ["name", "id"]
        assert person["resolver"]["service"] == "entity"
        # The intrinsic ``id`` key is always present.
        assert "id" in person["keys"]

        name_key = person["keys"]["name"]
        assert set(name_key.keys()) == {
            "match",
            "editable",
            "searchable",
            "filterable",
            "sortable",
            "type",
            # Search capabilities. Structural only — still no
            # values, no allowedValues, no defaults. A capability is an
            # eligibility ceiling a profile may narrow, never a query grant:
            # binding is what grants (plan F.0).
            "keywordEligible",
            "facetEligible",
            "inlineFilterEligible",
            "valueSuggestEligible",
            "resultReturnEligible",
            "allowedOperators",
        }
        assert name_key["match"] == ["exact", "prefix"]
        assert name_key["type"] == "string"
        assert name_key["filterable"] is True
        assert name_key["sortable"] is True
        # A searchable string field is fullText-eligible; a filterable field is
        # facet/inline eligible by default. Both derive from the legacy spine so
        # existing schemas gain capabilities without an edit.
        assert name_key["keywordEligible"] == "fullText"
        assert name_key["facetEligible"] is True
        assert name_key["inlineFilterEligible"] is True
        assert "containsAny" in name_key["allowedOperators"]

    def test_geo_classified_field_exposes_its_type(self) -> None:
        """A resolved ``geoPoint`` field surfaces as
        ``keys.{name}.type == "geoPoint"`` — the classification travels on the
        EXISTING ``type`` slot, so no new capability plumbing exists to break.

        This is the whole consumer contract: the map-binding
        validator and the wizard's location signal read this VALUE. They must
        never import the schema domain (different Lambda layer).
        """
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                default_key_policy=["name"],
            )
        ]
        resolved = {
            "sch-a-person": [
                _rf("name", "string", match_strategies=("exact", "prefix")),
                _rf(
                    "shootLocation",
                    "geoPoint",
                    filterable=True,
                    constraints={"lat": 45.5019, "lon": -73.5674},
                ),
            ]
        }
        port = _FakePort(definitions, resolved)
        doc = build_capabilities_document("tenant-a", port)

        geo_key = doc["resolvableTypes"]["person"]["keys"]["shootLocation"]
        assert geo_key["type"] == "geoPoint"
        # Same tuple shape as every other key — geo is not a special case. Compared against
        # a SIBLING key rather than a hard-coded list: the point is that geo carries no extra
        # and no fewer fields than an ordinary field, and a literal set turns every legitimate
        # addition to the key shape into a failure in a test about geo classification.
        sibling_key = doc["resolvableTypes"]["person"]["keys"]["name"]
        assert set(geo_key.keys()) == set(sibling_key.keys())
        # And the slot the consumer contract actually reads is present.
        assert "type" in geo_key
        # Structural only: the declared anchor coordinate is NOT a value the
        # document may carry.
        import json

        serialized = json.dumps(doc)
        assert "45.5019" not in serialized
        assert "-73.5674" not in serialized
        # A non-geo sibling is not mislabelled.
        assert doc["resolvableTypes"]["person"]["keys"]["name"]["type"] == "string"

    def test_title_field_falls_back_to_name(self) -> None:
        """``displayField`` defaults to ``"name"`` when the
        presentation block omits ``titleField``."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                presentation=None,
            )
        ]
        port = _FakePort(definitions, {"sch-a-person": []})
        doc = build_capabilities_document("tenant-a", port)
        assert doc["resolvableTypes"]["person"]["displayField"] == "name"


# ---------------------------------------------------------------------------
# No values in the contract
# ---------------------------------------------------------------------------


class TestNoValuesInContract:
    def test_enum_allowed_values_never_leak(self) -> None:
        """A schema whose field carries ``allowedValues`` MUST NOT
        expose them in the capabilities document."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                default_key_policy=["name"],
            )
        ]
        forbidden_values = ["actor", "director", "producer"]
        resolved = {
            "sch-a-person": [
                _rf(
                    "role",
                    "enum",
                    constraints={"allowedValues": forbidden_values},
                ),
            ]
        }
        port = _FakePort(definitions, resolved)
        doc = build_capabilities_document("tenant-a", port)

        # Serialize the whole doc and grep for the forbidden values — the
        # cheapest guard against future refactors accidentally re-adding
        # them via a helper.
        import json

        serialized = json.dumps(doc)
        for v in forbidden_values:
            assert v not in serialized, f"Violation: enum value {v!r} leaked into doc"

    def test_default_values_never_leak(self) -> None:
        """Field ``default_value`` is a data-bearing artifact and never
        surfaces in the capabilities contract."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
            )
        ]
        sentinel = "SECRET-DEFAULT-VALUE-DO-NOT-EXPOSE"
        rf = _rf("name", "string")
        rf = dataclasses.replace(rf, default_value=sentinel)
        port = _FakePort(definitions, {"sch-a-person": [rf]})
        doc = build_capabilities_document("tenant-a", port)

        import json

        assert sentinel not in json.dumps(doc)


# ---------------------------------------------------------------------------
# Strict tenant filtering
# ---------------------------------------------------------------------------


class TestStrictTenantFiltering:
    def test_tenant_b_never_sees_tenant_a_overrides(self) -> None:
        """A tenant-A-only entity type must not leak into tenant B's doc."""
        # Only tenant-a has ``project`` (a tenant-authored entity type).
        # SYSTEM has ``person``; tenant B should see person but never project.
        definitions = [
            _person_definition(tenant_id="SYSTEM", schema_id="sch-sys-person"),
            {
                "schema_id": "sch-a-project",
                "tenant_id": "tenant-a",
                "scope": "entity",
                "grain": "whole",
                "name": "project",
                "display_name": "Project",
                "schema_status": "active",
                "active_majors": [1],
                "latest_version_by_major": {1: "sv-1"},
                "presentation": None,
                "default_key_policy": [],
            },
        ]
        resolved = {
            "sch-sys-person": [_rf("name", "string")],
            "sch-a-project": [_rf("codeName", "string")],
        }
        port = _FakePort(definitions, resolved)

        doc_b = build_capabilities_document("tenant-b", port)
        assert "person" in doc_b["resolvableTypes"]
        assert "project" not in doc_b["resolvableTypes"]

        doc_a = build_capabilities_document("tenant-a", port)
        assert "project" in doc_a["resolvableTypes"]

    def test_tenant_shadow_of_system_wins(self) -> None:
        """When a tenant defines the same name as a system entity type, the
        tenant's definition wins on collision (tenant-wins precedence)."""
        definitions = [
            _person_definition(
                tenant_id="SYSTEM",
                schema_id="sch-sys-person",
            ),
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                presentation={"plural_display_name": "Tenant A People"},
            ),
        ]
        resolved = {
            "sch-sys-person": [_rf("name", "string")],
            "sch-a-person": [_rf("name", "string"), _rf("nickname", "string")],
        }
        port = _FakePort(definitions, resolved)
        doc = build_capabilities_document("tenant-a", port)

        person = doc["resolvableTypes"]["person"]
        # Tenant-A's presentation labels win — the plural comes from tenant.
        assert person.get("pluralDisplayName") == "Tenant A People"
        # Tenant-A's resolved fields include ``nickname``; system's did not.
        assert "nickname" in person["keys"]


# ---------------------------------------------------------------------------
# Lifecycle (deprecated flagged, archived dropped)
# ---------------------------------------------------------------------------


class TestLifecycle:
    def test_deprecated_type_stays_listed_and_flagged(self) -> None:
        """Deprecated types stay listed with ``deprecated: true`` so
        existing data keeps working (SCHEMA-017 lifecycle)."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                schema_status="deprecated",
            )
        ]
        port = _FakePort(definitions, {"sch-a-person": [_rf("name", "string")]})
        doc = build_capabilities_document("tenant-a", port)
        assert "person" in doc["resolvableTypes"]
        assert doc["resolvableTypes"]["person"]["deprecated"] is True

    def test_archived_type_drops_entirely(self) -> None:
        """Archived types are dropped from the document."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                schema_status="archived",
            )
        ]
        port = _FakePort(definitions, {"sch-a-person": [_rf("name", "string")]})
        doc = build_capabilities_document("tenant-a", port)
        assert "person" not in doc["resolvableTypes"]


# ---------------------------------------------------------------------------
# (intrinsic) — ETag stability + tenant baked in
# ---------------------------------------------------------------------------


class TestETag:
    def test_hash_stable_across_rebuilds_of_same_content(self) -> None:
        """The same registry state yields the same content hash across
        rebuilds — a projection restore must not spuriously flip the ETag."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
                default_key_policy=["name"],
            )
        ]
        resolved = {"sch-a-person": [_rf("name", "string")]}
        port = _FakePort(definitions, resolved)

        doc1 = build_capabilities_document("tenant-a", port)
        doc2 = build_capabilities_document("tenant-a", port)
        assert compute_document_hash(doc1, "tenant-a") == compute_document_hash(doc2, "tenant-a")

    def test_tenant_identity_baked_into_hash(self) -> None:
        """Two tenants never share an ETag — even when their
        documents happen to serialize identically."""
        # Both tenants have identical documents (only the SYSTEM entity type
        # + asset + collection). Without the tenant identity input, the hash
        # would collide.
        definitions = [_person_definition(tenant_id="SYSTEM", schema_id="sch-sys-person")]
        port = _FakePort(definitions, {"sch-sys-person": [_rf("name", "string")]})
        doc_a = build_capabilities_document("tenant-a", port)
        doc_b = build_capabilities_document("tenant-b", port)

        # Documents may serialize identically (system-only content) — but
        # the ETags MUST NOT match.
        assert compute_document_hash(doc_a, "tenant-a") != compute_document_hash(doc_b, "tenant-b")

    def test_hash_flips_on_content_change(self) -> None:
        """A schema change produces a different content hash."""
        d0 = _person_definition(tenant_id="tenant-a", schema_id="sch-a-person")
        port0 = _FakePort([d0], {"sch-a-person": [_rf("name", "string")]})
        doc0 = build_capabilities_document("tenant-a", port0)

        # Same tenant, added a sortable field → capability tuple changes.
        port1 = _FakePort(
            [d0],
            {"sch-a-person": [_rf("name", "string"), _rf("nickname", "string", sortable=True)]},
        )
        doc1 = build_capabilities_document("tenant-a", port1)

        assert compute_document_hash(doc0, "tenant-a") != compute_document_hash(doc1, "tenant-a")


# ---------------------------------------------------------------------------
# Terminology guard
# ---------------------------------------------------------------------------


class TestTerminologyGuard:
    def test_document_never_uses_word_namespace_for_resolvable_types(self) -> None:
        """The document never uses the word "namespace" for
        resolvable types (reserved for metadata-versioning NAMESPACE)."""
        definitions = [
            _person_definition(
                tenant_id="tenant-a",
                schema_id="sch-a-person",
            )
        ]
        port = _FakePort(definitions, {"sch-a-person": [_rf("name", "string")]})
        doc = build_capabilities_document("tenant-a", port)

        # Walk every key + string value; case-insensitively; ensure "namespace"
        # never appears. String-level check is coarse but load-bearing — this
        # is the terminology guard, not the semantic one.
        def _walk(v: Any) -> None:
            if isinstance(v, dict):
                for k, sub in v.items():
                    assert "namespace" not in str(k).lower(), (
                        f"terminology guard: key {k!r} in doc uses 'namespace'"
                    )
                    _walk(sub)
            elif isinstance(v, list):
                for item in v:
                    _walk(item)
            elif isinstance(v, str):
                assert "namespace" not in v.lower(), (
                    f"terminology guard: string {v!r} uses 'namespace'"
                )

        _walk(doc)


# ---------------------------------------------------------------------------
# Resolver-routes parity (Tech Plan resolver-routing convention)
# ---------------------------------------------------------------------------


class TestResolverRoutesParity:
    def test_domain_mirror_matches_authoritative_infra_constants(self) -> None:
        """The schema-domain resolver-routes mirror must equal the CDK
        constants source of truth — byte-for-byte."""
        # Load the CDK source file by path to prove parity. Not ``from constants...``: the
        # bare ``constants`` name does not resolve from the schema test path, which made
        # this test skip every time. The file has no imports beyond ``__future__``.
        import importlib.util
        from pathlib import Path

        from infra.constants import RESOLVER_ROUTES as DOMAIN_ROUTES

        source = (
            Path(__file__).resolve().parents[4] / "infra" / "constants" / "_services" / "schema.py"
        )
        spec = importlib.util.spec_from_file_location("_cdk_schema_constants", source)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        SchemaService = module.SchemaService

        infra_routes = SchemaService.ResolverRoutes.ROUTES  # type: ignore[attr-defined]
        assert infra_routes == DOMAIN_ROUTES, (
            "resolver-routes drift between infra/constants and schema domain"
        )
