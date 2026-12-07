"""http-request (1.3.1): every output shape the handler returns matches the manifest.

Required by extensions/nodes/tests/test_declared_outputs_are_checked_against_the_handler.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from test_handler import JSON, Server, _run

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
#: Paging fields a request that does not page leaves out (declared on success since 1.1.0).
_PAGING = ("items", "items_inline", "items_uri", "count", "pages", "stopped", "pagination")


def _not_paged(handle: str) -> tuple[str, ...]:
    from medialake_node_core.output_contract import declared_output_paths

    declared = declared_output_paths(_MANIFEST, handle=handle)
    return tuple(p for p in declared if p.split(".", 1)[0] in _PAGING)


@pytest.mark.parametrize(
    ("handle", "status"), [("success", 200), ("client_error", 404), ("server_error", 500)]
)
def test_each_outcome_matches_the_declaration(handle: str, status: int) -> None:
    out = _run(
        {"url": "https://api.example.com/x", "failOnError": False},
        Server((status, {"ok": status < 300}, JSON)),
    )
    assert out.routing_key == handle
    assert_output_matches_manifest(
        out.data, _MANIFEST, handle=handle, absent_ok=_not_paged(handle), label=handle
    )


def test_a_paged_success_matches_the_declaration() -> None:
    from test_pagination import _query
    from test_pagination import _run as _run_paged

    def route(host, path):
        page = int(_query(path).get("page", "1"))
        link = (
            {"Link": f'<https://api.example.com/v1/items?page={page + 1}>; rel="next"'}
            if page < 2
            else {}
        )
        return 200, [{"id": page}], link

    out, _, _ = _run_paged(route, paginate="auto")
    assert out.data["pages"] == 2
    assert_output_matches_manifest(out.data, _MANIFEST, handle="success", label="paged")
