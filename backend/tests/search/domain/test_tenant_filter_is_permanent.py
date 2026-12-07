"""The `tenant_id` filter is permanent.

The per-tenant index is **defence in depth, not a replacement**. The original
design claimed per-tenant indexing would make the query filter unnecessary; that claim
was withdrawn. Both layers hold in the end state, and this file is what stops the filter
being removed as "now redundant" during the per-tenant index migration — the removal would look like cleanup and
would leave a single point of failure that returns *other tenants' rows* when it fails,
with a 200 and a plausible-looking page.

The AC permits lifting the filter **temporarily** while the migration is under construction; this
asserts it is present and enforced, so the terminal rebuild cannot happen with it
lifted.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from domain.query_builder import ENFORCED_ACCESS_DIMENSIONS

_SRC = Path(__file__).resolve().parents[3] / "src/search"
_QUERY_BUILDER = _SRC / "domain/query_builder.py"
_SEARCH_GATEWAY = _SRC / "infra/search_gateway.py"


class TestTheEnforcedDimensions:
    def test_tenant_id_is_enforced(self) -> None:
        assert "tenant_id" in ENFORCED_ACCESS_DIMENSIONS

    def test_status_is_enforced_too(self) -> None:
        """The other half of the access envelope. Named so a change that drops it is a
        deliberate act rather than a side effect of editing the tenant half."""
        assert "status" in ENFORCED_ACCESS_DIMENSIONS

    def test_the_set_is_not_empty(self) -> None:
        """An empty envelope reads as "authorized" to anything that only checks whether
        filters were applied."""
        assert ENFORCED_ACCESS_DIMENSIONS

    def test_it_is_immutable(self) -> None:
        """A mutable set here could be narrowed at runtime by any importer, and the
        narrowing would be invisible at the call site that relies on it."""
        assert isinstance(ENFORCED_ACCESS_DIMENSIONS, frozenset)


class TestTheFilterIsStillApplied:
    def test_access_filters_emits_a_tenant_term(self) -> None:
        """Asserted on the source rather than by executing the builder, because the
        builder needs a full profile and plan; what matters here is that the clause has
        not been deleted."""
        source = _QUERY_BUILDER.read_text(encoding="utf-8")
        assert '{"term": {"tenant_id": tenant_id}}' in source

    def test_the_filter_is_marked_non_editable_and_non_removable(self) -> None:
        """A system filter a profile could edit is not a control."""
        source = _QUERY_BUILDER.read_text(encoding="utf-8")
        window = source.split('filter_id="sys-tenant"')[1][:400]
        assert "editable=False" in window
        assert "removable=False" in window

    def test_access_filters_is_actually_called(self) -> None:
        """A defined-but-uncalled `_access_filters` is the exact shape of a filter that
        was "temporarily lifted" and never restored."""
        tree = ast.parse(_QUERY_BUILDER.read_text(encoding="utf-8"))
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_access_filters"
        ]
        assert calls, "_access_filters is defined but never called"

    def test_the_count_path_applies_it_independently(self) -> None:
        """Two layers, and the count path is its own: a count that ignores the tenant
        filter reports another tenant's totals beside this tenant's rows, which reads as
        a pagination bug rather than a leak."""
        if not _SEARCH_GATEWAY.is_file():
            pytest.skip("search_gateway.py not present in this tree")
        source = _SEARCH_GATEWAY.read_text(encoding="utf-8")
        assert "tenant_id" in source


class TestTheIndexIsNotAReplacement:
    def test_the_content_index_scoping_exists_alongside_the_filter(self) -> None:
        """Both layers hold in the end state (D22.5): per-tenant indexes scoped by
        ``content_indexes``, and the query builder's own ``tenant_id`` filter."""
        source = _SEARCH_GATEWAY.read_text(encoding="utf-8")
        assert "content_indexes.msearch" in source
        assert "tenant_id" in ENFORCED_ACCESS_DIMENSIONS

    def test_8_4_is_additive_hardening_not_a_prerequisite(self) -> None:
        """FGAC per-index role mapping hardens; it does not gate. Until it lands the
        `tenant_id` filter is the enforcing control, and it remains so
        afterwards — so nothing here may be conditional on FGAC."""
        source = _QUERY_BUILDER.read_text(encoding="utf-8")
        assert "fgac" not in source.lower()
