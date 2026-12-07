"""E2E: the capabilities contract.

Verification bar: one introspectable document, ETag-cacheable,
grants-aware in the ``?effective=true`` variant, carrying structure and never
values.
"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.e2e

CAPABILITY_KEYS = {"editable", "searchable", "filterable", "sortable", "type", "match"}


class TestIntrinsicDocument:
    def test_document_enumerates_entity_types_and_asset_family(self, api):
        payload = api.get("schemas/capabilities", expected=(200,))
        doc = payload["data"]
        types = doc.get("resolvableTypes") or {}
        assert "asset" in types, f"asset resource family missing: {sorted(types)}"
        assert types["asset"].get("kind") == "resourceFamily"
        for entity_type in ("person", "organization", "location", "topic", "story"):
            assert entity_type in types, f"{entity_type} missing from resolvableTypes"
            assert types[entity_type].get("kind") == "entityType"

    def test_grammar_block_is_single_at_sigil(self, api):
        doc = api.get("schemas/capabilities", expected=(200,))["data"]
        grammar = doc.get("grammar") or {}
        assert grammar.get("sigil") == "@"
        assert grammar.get("pattern") == "@{type}:{key}:{value}"
        assert grammar.get("omittedKey"), "grammar.omittedKey missing"

    def test_every_type_carries_resolver_and_display_field(self, api):
        doc = api.get("schemas/capabilities", expected=(200,))["data"]
        for name, entry in (doc.get("resolvableTypes") or {}).items():
            if name == "collection":
                continue  # dormant until the collections workstream
            assert entry.get("displayField"), f"{name}.displayField missing"
            resolver = entry.get("resolver")
            assert resolver, f"{name}.resolver missing (consumers would hardcode routing)"
            assert resolver.get("service"), f"{name}.resolver.service missing"
            assert resolver.get("endpointTemplate"), f"{name}.resolver.endpointTemplate missing"

    def test_keys_carry_the_capability_tuple(self, api):
        """Every key carries match + the four capability booleans + type."""
        doc = api.get("schemas/capabilities", expected=(200,))["data"]
        person = (doc.get("resolvableTypes") or {}).get("person") or {}
        keys = person.get("keys") or {}
        assert keys, "person has no keys"
        for key_name, key_entry in keys.items():
            missing = CAPABILITY_KEYS - set(key_entry)
            assert not missing, f"person.keys.{key_name} missing {sorted(missing)}"
            assert isinstance(key_entry["match"], list)
            for flag in ("editable", "searchable", "filterable", "sortable"):
                assert isinstance(key_entry[flag], bool), (
                    f"person.keys.{key_name}.{flag} is {key_entry[flag]!r}, not a bool"
                )

    def test_document_carries_no_field_values(self, api):
        """Structure only — no enum value lists, no data-bearing defaults."""
        doc = api.get("schemas/capabilities", expected=(200,))["data"]
        blob = json.dumps(doc)
        for forbidden in ("allowedValues", "defaultValue", "enumValues"):
            assert forbidden not in blob, f"capabilities document leaks {forbidden}"

    def test_etag_and_conditional_get(self, api):
        """ETag present; If-None-Match returns 304 with no body."""
        api.get("schemas/capabilities", expected=(200,))
        etag = api.etag()
        assert etag, "no ETag on the capabilities response"
        assert "private" in api.last_headers.get("cache-control", "")

        api.get("schemas/capabilities", headers={"If-None-Match": etag}, expected=(304,))
        assert api.last_status == 304


class TestEffectiveVariant:
    def test_effective_variant_adds_metadata_namespaces(self, api):
        """``?effective=true`` renders the caller's own grants."""
        payload = api.get("schemas/capabilities?effective=true", expected=(200,))
        doc = payload["data"]
        assert payload.get("meta", {}).get("effective") is True
        assert "metadataNamespaces" in doc, "effective document has no metadataNamespaces section"
        assert isinstance(doc["metadataNamespaces"], dict)

    def test_intrinsic_document_never_carries_metadata_namespaces(self, api):
        doc = api.get("schemas/capabilities", expected=(200,))["data"]
        assert "metadataNamespaces" not in doc

    def test_effective_variant_is_not_shared_cacheable(self, api):
        """cache-safety: private + Vary: Authorization, distinct ETag."""
        api.get("schemas/capabilities", expected=(200,))
        intrinsic_etag = api.etag()

        api.get("schemas/capabilities?effective=true", expected=(200,))
        effective_etag = api.etag()
        headers = api.last_headers

        assert effective_etag, "no ETag on the effective variant"
        assert effective_etag != intrinsic_etag, (
            "effective ETag collides with the shared intrinsic ETag"
        )
        assert "private" in headers.get("cache-control", "")
        assert "authorization" in headers.get("vary", "").lower(), (
            f"effective variant missing Vary: Authorization (vary={headers.get('vary')!r})"
        )

    def test_effective_variant_conditional_get(self, api):
        api.get("schemas/capabilities?effective=true", expected=(200,))
        etag = api.etag()
        api.get(
            "schemas/capabilities?effective=true",
            headers={"If-None-Match": etag},
            expected=(304,),
        )
