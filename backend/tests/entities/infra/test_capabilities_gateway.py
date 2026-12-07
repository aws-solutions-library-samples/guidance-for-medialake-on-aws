"""Capabilities-document projection for the location write."""

from __future__ import annotations

from infra.capabilities_gateway import capabilities_from_document

DOC = {
    "resolvableTypes": {
        "location": {
            "keys": {
                "coordinates": {"type": "geoPoint", "editable": True},
                "id": {"type": "string", "editable": False},
                "address": {"type": "string"},
                "weird": "not-a-dict",
            }
        },
        "person": {"keys": {}},
    }
}


def test_projects_keys_onto_the_compiled_field_shape():
    caps = capabilities_from_document(DOC, "location")
    assert {k: {f: v[f] for f in ("fieldType", "editable")} for k, v in caps.items()} == {
        "coordinates": {"fieldType": "geoPoint", "editable": True},
        "id": {"fieldType": "string", "editable": False},
        # A key with no editable flag is editable, like the compiler's default.
        "address": {"fieldType": "string", "editable": True},
    }
    # The query flags ride along for list filters and sorts; absent means False.
    assert all(set(v) == {"fieldType", "editable", "filterable", "sortable"} for v in caps.values())


def test_unknown_type_or_malformed_document_is_none():
    assert capabilities_from_document(DOC, "vehicle") is None
    assert capabilities_from_document({}, "location") is None
    assert capabilities_from_document({"resolvableTypes": {"location": "x"}}, "location") is None
