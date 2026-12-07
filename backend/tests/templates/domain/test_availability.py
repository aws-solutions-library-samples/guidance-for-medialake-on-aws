"""Unit tests for the pure availability visibility helper."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.availability import is_visible_to_tenant


def _visible(
    mode, tenant_ids, tenant_id, *, availability_state="active", publication_state="published"
):
    return is_visible_to_tenant(
        tenant_id=tenant_id,
        availability_state=availability_state,
        publication_state=publication_state,
        mode=mode,
        tenant_ids=tenant_ids,
    )


class TestVisibility:
    def test_all_tenants_visible(self) -> None:
        assert _visible("all_tenants", [], "t-1") is True

    def test_allow_tenants(self) -> None:
        assert _visible("allow_tenants", ["t-1"], "t-1") is True
        assert _visible("allow_tenants", ["t-1"], "t-2") is False

    def test_deny_tenants(self) -> None:
        assert _visible("deny_tenants", ["t-1"], "t-1") is False
        assert _visible("deny_tenants", ["t-1"], "t-2") is True

    @pytest.mark.parametrize("state", ["hidden", "disabled"])
    def test_browse_invisible_states(self, state) -> None:
        """``hidden`` and ``disabled`` are both absent from browse.

        They differ by verb, not by browse visibility: ``hidden`` still resolves
        by direct reference for import, ``disabled`` never does. See
        ``test_availability_specification.py`` for the per-verb corpus.
        """
        assert _visible("all_tenants", [], "t-1", availability_state=state) is False

    def test_region_blocked_is_visible_and_flagged_not_hidden(self) -> None:
        """An environment failure flags the entry, it does not hide it.

        Previously ``region_blocked`` was treated as invisible. That is wrong per
        a tenant that passes targeting but fails a region check must
        see the entry with the reason, so it can act on it, rather than being
        told the entry does not exist.
        """
        assert _visible("all_tenants", [], "t-1", availability_state="region_blocked") is True

        from templates.domain.availability import (
            EntryState,
            Outcome,
            RequestEnv,
            evaluate,
        )

        decision = evaluate(
            "import",
            EntryState(availability_state="region_blocked"),
            RequestEnv(tenant_id="t-1"),
        )
        assert decision.outcome is Outcome.BLOCKED
        assert decision.importable is False
        assert decision.gate == "region"

    def test_unpublished_never_visible(self) -> None:
        assert _visible("all_tenants", [], "t-1", publication_state="draft") is False

    def test_unknown_mode_is_hidden(self) -> None:
        assert _visible("bogus", [], "t-1") is False
