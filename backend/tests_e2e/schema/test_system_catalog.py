"""E2E: the seeded system catalog is present after deploy.

Verification bar: "system catalog present post-deploy" and
"GET /v1/schemas returns seeded system + tenant schemas immediately after
deploy + seed".

**The expectations are DERIVED from the shipped seeder, not listed here**.
They were listed, and every list had gone stale in the same direction — asserting the
presence of types that were deliberately **withdrawn**:

* three entity types (`organization`, `topic`, `story`) — withdrawn;
* six of the seven segment kinds (`shot`, `scene`, `chapter`, `highlight`, `story`,
  `lyric-line`) — withdrawn, and the three lanes that replaced them
  (`transcript`, `person-appearance`, `video-shot`) were not expected at all;
* the whole `observation-schemas` sub-collection, whose only member was `track-cue` —
  withdrawn with the `observation` grain itself.

All eleven still **ship as importable templates**; `backend/tests/schema/workers/
test_withdrawn_types_are_gone.py` and `backend/tests/templates/
test_withdrawn_type_templates.py` are the two halves of that contract. So this suite
would have failed against a *correctly* deployed environment, on three of its
assertions, and each failure would have read as "the seeder is broken" rather than "this
test is out of date". That is the worst possible time to learn it: the terminal rebuild runs the
full pass against a freshly rebuilt environment and it is the terminal acceptance gate.

Deriving from `SYSTEM_CATALOG` also makes the suite self-maintaining in the direction
that matters: adding a seeded type without deploying it now fails here, and withdrawing
one no longer requires remembering this file.
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

# The Schema Service's workers use Lambda-style bare ``domain.*`` / ``workers.*``
# imports, so its source root has to be on the path before ``SYSTEM_CATALOG`` can be
# read. Same approach as ``test_withdrawn_types_are_gone.py``, which reads the same
# catalog for the opposite assertion.
_SCHEMA_SRC = str(Path(__file__).resolve().parents[2] / "src" / "schema")
if _SCHEMA_SRC not in sys.path:
    sys.path.insert(0, _SCHEMA_SRC)
os.environ.setdefault("SCHEMA_TABLE_NAME", "e2e-schema-table")
os.environ.setdefault("EVENT_BUS_NAME", "e2e-event-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from workers.system_type_seeder.handler import SYSTEM_CATALOG  # noqa: E402


def _seeded() -> dict[tuple[str, str], set[str]]:
    """Seeded names grouped by ``(scope, grain)`` — the authoritative expectation."""
    grouped: dict[tuple[str, str], set[str]] = defaultdict(set)
    for spec in SYSTEM_CATALOG:
        raw = spec if isinstance(spec, dict) else vars(spec)
        grouped[(raw.get("scope"), raw.get("grain"))].add(raw.get("name"))
    return grouped


_SEEDED = _seeded()

#: `(scope, grain)` → the typed sub-collection the API exposes it under.
_SUB_COLLECTIONS: dict[tuple[str, str], str] = {
    ("asset", "whole"): "asset-schemas",
    ("asset", "segment"): "segment-schemas",
    ("asset", "representation"): "representation-schemas",
    ("entity", "whole"): "entity-types",
    ("relationship", "whole"): "relationship-types",
}

EXPECTED_ASSET_SCHEMAS = _SEEDED[("asset", "whole")]
EXPECTED_ENTITY_TYPES = _SEEDED[("entity", "whole")]
EXPECTED_SEGMENT_KINDS = _SEEDED[("asset", "segment")]
EXPECTED_REPRESENTATION = _SEEDED[("asset", "representation")]
EXPECTED_RELATIONSHIP_TYPES = _SEEDED[("relationship", "whole")]


class TestTheExpectationsAreRealBeforeAnythingIsDeployed:
    """Guards the derivation itself. If ``SYSTEM_CATALOG`` were unreadable — a bare import
    in a Lambda-style package is fragile — every set above would be empty and every
    ``missing`` check below would pass vacuously against an empty deployment. That is a
    green suite proving nothing, which is worse than the stale lists it replaces."""

    def test_the_catalog_was_actually_read(self):
        assert SYSTEM_CATALOG, "SYSTEM_CATALOG is empty — the seeder import failed"

    @pytest.mark.parametrize("key", sorted(_SUB_COLLECTIONS, key=str))
    def test_every_known_sub_collection_has_seeded_members(self, key):
        assert _SEEDED[key], f"nothing seeded for {key}; the catalog shape changed"

    def test_the_observation_grain_is_gone(self):
        """`observation` was retired as a grain. Its only member was `track-cue`,
        which now ships as the importable `track-cue-observation-schema` template filed
        under `segment-schemas` as an OUTPUT CONTRACT — the V2 shape that expresses what
        `grain=observation` was reaching for: a producer contract that stores nothing and
        mints no NAMESPACE record."""
        observation_grains = {grain for _scope, grain in _SEEDED if grain == "observation"}
        assert observation_grains == set(), (
            "the seeder declares an observation-grain schema; the grain is retired and "
            "`VALID_GRAINS` rejects it"
        )

    def test_no_seeded_group_falls_outside_the_known_sub_collections(self):
        """A `(scope, grain)` pair with no sub-collection is a seeded type no API route can
        return — seeded and unreachable, which discovery cannot distinguish from absent."""
        unmapped = {
            key: sorted(names) for key, names in _SEEDED.items() if key not in _SUB_COLLECTIONS
        }
        assert unmapped == {}, f"seeded but not addressable: {unmapped}"


class TestSystemCatalogSeeded:
    """AC1-the full designed catalog is seeded under PK=SYSTEM#SCHEMAS."""

    @pytest.mark.parametrize(
        ("key", "sub_collection"),
        sorted(_SUB_COLLECTIONS.items(), key=str),
        ids=lambda v: v if isinstance(v, str) else str(v),
    )
    def test_every_seeded_type_is_present(self, helpers, key, sub_collection):
        """One test per sub-collection, covering all five — the previous version checked
        four and asserted a fifth (`observation-schemas`) that no longer exists, while
        `relationship-types` was never checked at all."""
        names = helpers.system_names(sub_collection)
        missing = _SEEDED[key] - names
        assert not missing, (
            f"seeded {sub_collection} missing after deploy: {sorted(missing)} "
            f"(present: {sorted(names)})"
        )

    def test_the_withdrawn_types_did_not_come_back(self, helpers):
        """The other direction, and it needs asserting separately: every check above is a
        `missing` check, so a deployment that seeded MORE than the catalog declares would
        pass all of them. A withdrawn type reappearing in the seeded catalog while also
        shipping as a tenant-importable template makes one id mean two things — a type
        cannot be both platform-guaranteed and tenant-owned."""
        withdrawn_names = {
            "organization",
            "topic",
            "story",
            "shot",
            "scene",
            "chapter",
            "highlight",
            "lyric-line",
            "track-cue",
        }
        for key, sub_collection in _SUB_COLLECTIONS.items():
            names = helpers.system_names(sub_collection)
            resurrected = (names & withdrawn_names) - _SEEDED[key]
            assert not resurrected, (
                f"{sub_collection} contains withdrawn types: {sorted(resurrected)}"
            )

    def test_entity_types_ship_default_presentation(self, helpers):
        """Every system entity type carries presentation."""
        items = [i for i in helpers.list_typed("entity-types") if i.get("origin") == "system"]
        assert items, "no system entity types returned"
        for item in items:
            presentation = item.get("presentation")
            assert presentation, f"{item['name']} has no presentation block"
            for key in ("icon", "color", "pluralDisplayName", "titleField"):
                assert presentation.get(key), f"{item['name']}.presentation.{key} missing"

    def test_entity_types_default_key_policy_is_slug_then_name(self, helpers):
        """System entity types resolve on slug then name."""
        items = [i for i in helpers.list_typed("entity-types") if i.get("origin") == "system"]
        for item in items:
            assert item.get("defaultKeyPolicy") == ["slug", "name"], (
                f"{item['name']} defaultKeyPolicy = {item.get('defaultKeyPolicy')}"
            )

    def test_system_base_carries_external_id_interop_key(self, helpers):
        """System.base carries externalId (editable, filterable, exact)."""
        base = next(
            (
                i
                for i in helpers.list_typed("asset-schemas")
                if i.get("name") == "base" and i.get("origin") == "system"
            ),
            None,
        )
        assert base, "system 'base' asset schema not found"
        detail = helpers.get_schema("asset-schemas", base["schemaId"])
        fields = ((detail.get("currentVersion") or {}).get("fields")) or []
        external = next((f for f in fields if f.get("name") == "externalId"), None)
        assert external, (
            f"externalId not on system.base (fields: {[f.get('name') for f in fields]})"
        )
        assert external.get("filterable") is True
        assert external.get("editable") is True
        assert "exact" in (external.get("matchStrategies") or [])

    def test_system_entity_types_carry_slug_key(self, helpers):
        """System entity types carry a slug field matching exact|prefix."""
        person = next(
            (
                i
                for i in helpers.list_typed("entity-types")
                if i.get("name") == "person" and i.get("origin") == "system"
            ),
            None,
        )
        assert person, "system 'person' entity type not found"
        detail = helpers.get_schema("entity-types", person["schemaId"])
        fields = ((detail.get("currentVersion") or {}).get("fields")) or []
        slug = next((f for f in fields if f.get("name") == "slug"), None)
        assert slug, f"slug not on system.person (fields: {[f.get('name') for f in fields]})"
        strategies = set(slug.get("matchStrategies") or [])
        assert {"exact", "prefix"} <= strategies, f"slug matchStrategies = {sorted(strategies)}"


class TestSystemCatalogImmutability:
    """Tenant modification of a seeded record fails 403."""

    def test_tenant_cannot_patch_a_system_schema(self, api, helpers):
        video = next(
            (
                i
                for i in helpers.list_typed("asset-schemas")
                if i.get("name") == "video" and i.get("origin") == "system"
            ),
            None,
        )
        assert video, "system 'video' asset schema not found"
        detail = helpers.get_schema("asset-schemas", video["schemaId"])
        etag = detail.get("_etag", "")
        api.patch(
            f"schemas/asset-schemas/{video['schemaId']}",
            {"description": "e2e tamper attempt"},
            headers={"If-Match": etag},
            expected=(403,),
        )


class TestDiscovery:
    """Discovery returns the seeded catalog; never a silent empty page."""

    def test_discovery_returns_system_schemas(self, api):
        payload = api.get("schemas?pageSize=100", expected=(200,))
        items = (payload.get("data") or {}).get("items") or []
        assert items, (
            "GET /v1/schemas returned no items — the schema index is empty or "
            "the projection worker never ran"
        )
        names = {i.get("name") for i in items}
        assert EXPECTED_ASSET_SCHEMAS & names, (
            f"no system asset schemas in discovery results: {sorted(names)}"
        )

    def test_discovery_filters_by_scope(self, api):
        payload = api.get("schemas?scope=entity&pageSize=100", expected=(200,))
        items = (payload.get("data") or {}).get("items") or []
        assert items, "no entity-scope schemas in discovery"
        assert all(i.get("scope") == "entity" for i in items)
