"""Route→permission pin for the per-path content-index readiness read.

The route sits beside the search-index reads and needs the same ``search:read`` grant. A caller
without it is refused at the edge, and an unmapped route would fail closed for everyone, so the
mapping is pinned directly.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import get_required_permission  # noqa: E402

_NOT_FOUND = get_required_permission("GET", "no/such/route/anywhere")


@pytest.mark.parametrize("family", ["assets", "entities"])
def test_the_paths_read_needs_search_read(family: str) -> None:
    assert (
        get_required_permission("GET", f"indexes/content-indexes/{family}/paths") == "search:read"
    )


def test_only_the_read_is_mapped() -> None:
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert get_required_permission(method, "indexes/content-indexes/assets/paths") == _NOT_FOUND
