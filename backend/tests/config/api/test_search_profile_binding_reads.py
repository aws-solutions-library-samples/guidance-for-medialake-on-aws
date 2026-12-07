"""Every read of `_bindings_for` must go through `BindingSet`, not a bare `.bindings`.

`_bindings_for` returns a :class:`BindingSet` keyed by projection. A
`BindingSet` has `by_projection`; it has NO `bindings` attribute, so `bindings.bindings`
raises `AttributeError` — which Powertools turns into a 500. The reads this pins:

* ``_capabilities_for`` — every publish and validate of a search profile.
* ``list_bindable_fields`` (two reads) — ``GET /config/settings/search/fields``.

A `BindingProjection` and a `BindingSet` are interchangeable right up to the attribute
read, so a single-projection fixture hides the difference entirely. This module pins the
shape with a real multi-projection set rather than any one call site, so the next such
read fails here.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from domain.search_binding import BindingProjection, BindingSet, FieldBinding, Operation
from routes import search_profiles as sp

_ROUTE_SOURCE = pathlib.Path(sp.__file__)


def _binding(field_id: str, projection: str, ops: dict[Operation, str]) -> FieldBinding:
    return FieldBinding(
        field_id=field_id,
        projection=projection,
        projection_revision=1,
        mapping_type="text",
        operation_fields=ops,
    )


@pytest.fixture
def two_projections() -> BindingSet:
    """A set where each field is bound in exactly ONE projection — the real shape.

    A single-projection fixture is precisely what let the bug through, so this refuses
    to use one.
    """
    return BindingSet(
        {
            "asset": BindingProjection(
                projection="asset",
                revision=1,
                manifest_hash="h1",
                bindings={
                    "fld-title": _binding(
                        "fld-title",
                        "asset",
                        {Operation.KEYWORD: "title", Operation.FACET: "title.keyword"},
                    )
                },
            ),
            "segment": BindingProjection(
                projection="segment",
                revision=1,
                manifest_hash="h2",
                bindings={
                    "fld-label": _binding("fld-label", "segment", {Operation.KEYWORD: "label"})
                },
            ),
        }
    )


class TestTheTwoTypesAreNotInterchangeable:
    def test_a_set_has_no_bindings_attribute(self):
        """If this starts failing, the types have converged again and the whole class of
        bug is back."""
        assert not hasattr(BindingSet(), "bindings")
        assert hasattr(BindingSet(), "by_projection")

    def test_a_projection_does_have_one(self):
        """Which is why the mistake reads naturally — the INNER type has the attribute,
        so `bindings.bindings` looks right at every call site."""
        projection = BindingProjection(projection="p", revision=1, manifest_hash="h")
        assert hasattr(projection, "bindings")


class TestNoRouteReadsBindingsOffTheSet:
    def test_no_source_line_reads_dot_bindings_off_a_binding_set(self):
        """A source-level guard, because reproducing the runtime failure needs a deployed
        tenant with more than one activated projection, and no type checker sees it."""
        offenders = [
            f"{n}: {line.strip()}"
            for n, line in enumerate(_ROUTE_SOURCE.read_text().splitlines(), start=1)
            if re.search(r"\bbindings\.bindings\b", line) and not line.strip().startswith("#")
        ]
        assert offenders == []


class TestCapabilitiesUnionEveryProjection:
    def test_it_does_not_raise_on_a_real_binding_set(self, monkeypatch, two_projections):
        """The regression itself: this raised `AttributeError`, so every publish returned
        a 500 instead of a gate decision — the profile could never be published at all."""
        monkeypatch.setattr(sp, "_bindings_for", lambda _tenant: two_projections)
        sp._capabilities_for("t-1")

    def test_it_reports_fields_from_every_projection(self, monkeypatch, two_projections):
        """A field bound in one projection is still a capability of the profile. Reading a
        single projection would silently drop every other channel's fields, which is the
        same mistake `BindingSet` was introduced to fix one layer down."""
        monkeypatch.setattr(sp, "_bindings_for", lambda _tenant: two_projections)
        caps = sp._capabilities_for("t-1")
        assert set(caps) == {"fld-title", "fld-label"}
        assert caps["fld-title"]["keyword_eligible"] == "fullText"
        assert caps["fld-title"]["facet_eligible"] is True
        assert caps["fld-label"]["facet_eligible"] is False

    def test_an_empty_set_yields_no_capabilities(self, monkeypatch):
        """Empty rather than raising: a tenant whose bindings are not activated yet is a
        degradation the publish gate names, not a crash."""
        monkeypatch.setattr(sp, "_bindings_for", lambda _tenant: BindingSet())
        assert sp._capabilities_for("t-1") == {}


class TestTheCatalogSearch:
    """`GET /config/settings/search/fields?search=` narrows by field id or label."""

    @staticmethod
    def _call(monkeypatch, two_projections, search: str | None) -> list[str]:
        import json
        from unittest.mock import MagicMock

        from infra import schema_gateway

        declared = [{"fieldId": "fld-codec", "displayName": "Video Codec"}]
        monkeypatch.setattr(sp, "_bindings_for", lambda _tenant: two_projections)
        monkeypatch.setattr(sp, "get_current_context", lambda: MagicMock(tenant_id="t-1"))
        monkeypatch.setattr(schema_gateway, "declared_fields", lambda _t: (declared, True))
        event = MagicMock()
        event.get_query_string_value.side_effect = lambda name, default=None: (
            search if name == "search" else default
        )
        monkeypatch.setattr(sp.app, "current_event", event, raising=False)
        response = sp.list_bindable_fields()
        body = response.body if hasattr(response, "body") else response["body"]
        payload = json.loads(body)
        data = payload.get("data", payload)
        return sorted(f["fieldId"] for f in data["fields"])

    def test_no_search_returns_every_field(self, monkeypatch, two_projections):
        assert self._call(monkeypatch, two_projections, None) == [
            "fld-codec",
            "fld-label",
            "fld-title",
        ]

    def test_search_matches_the_label_case_insensitively(self, monkeypatch, two_projections):
        assert self._call(monkeypatch, two_projections, "video") == ["fld-codec"]

    def test_search_matches_the_field_id(self, monkeypatch, two_projections):
        assert self._call(monkeypatch, two_projections, "LABEL") == ["fld-label"]

    def test_a_blank_search_is_no_search(self, monkeypatch, two_projections):
        assert len(self._call(monkeypatch, two_projections, "  ")) == 3
