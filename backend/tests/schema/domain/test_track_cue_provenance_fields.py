"""The track-cue contract's provenance fields, asserted where the catalog is importable.

## Why here

`tests/templates/test_track_cue_is_an_output_contract.py` used to assert each field's `type`,
`filterable`, `systemDefined` and `description` off the shipped body. A V2 body references
catalog fields by minted id and carries none of that — a field's type, capabilities and prose
are **one fact per field**, in the platform catalog, serving every block that mounts it. And the
catalog cannot be imported in a templates session, because `schema.domain.catalog` imports bare
`domain.*` which binds to `templates.domain` there.

So the split is: that file asserts WHICH fields the contract declares; this one asserts what
those fields ARE.

## What it protects

"Which cues came from the parser we replaced" is the question provenance exists to answer, and
an unfilterable string cannot answer it. Keeping producer and version as two fields is what
makes "everything before v2" askable without parsing a string — and parsing a provenance string
is how it stops being trustworthy.

Validates: re-typed with provenance, its move to the catalog
"""

from __future__ import annotations

import pytest
from domain.catalog import CANONICAL_FIELDS

_BY_NAME = {f.name: f for f in CANONICAL_FIELDS}


@pytest.mark.parametrize("name", ["cueSource", "cueSourceVersion"])
class TestEachProvenanceFieldIsUsable:
    def test_it_is_in_the_platform_catalog(self, name):
        """Being canonical is what replaces V1's per-declaration `systemDefined`: the platform
        owns the field, and the seeder writes it with `Origin.SYSTEM`."""
        assert name in _BY_NAME, f"{name} is not a catalog field; sorted = {sorted(_BY_NAME)}"

    def test_it_is_a_string(self, name):
        assert _BY_NAME[name].field_type == "string"

    def test_it_is_filterable(self, name):
        assert _BY_NAME[name].filterable is True, (
            f"{name} is provenance and must be filterable — an unfilterable provenance string "
            "cannot answer the only question it exists for."
        )

    def test_it_is_not_client_editable(self, name):
        """A producer stamps it. A client editing its own provenance makes the field worse than
        absent, because it still looks authoritative."""
        assert _BY_NAME[name].editable is False

    def test_it_records_why_it_exists(self, name):
        assert _BY_NAME[name].description, (
            f"{name} has no description. It is one line for the whole platform now, so there is "
            "no per-schema copy to fall back on."
        )


class TestTheProducerAndItsVersionStaySeparate:
    def test_they_are_two_distinct_catalog_fields(self):
        assert _BY_NAME["cueSource"].field_id != _BY_NAME["cueSourceVersion"].field_id

    def test_the_version_field_says_why_it_is_not_folded_in(self):
        """The reasoning is the load-bearing part: collapsed into one string, neither
        "everything from this parser" nor "everything before v2" is askable."""
        description = _BY_NAME["cueSourceVersion"].description
        assert "cueSource" in description
        assert "separate" in description.lower()
