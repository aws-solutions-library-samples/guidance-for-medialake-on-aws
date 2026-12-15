"""Every notification deep link must land on a real frontend route.

A notification's ``action_url`` is followed verbatim by the bell, so a link the router
does not serve opens a Not Found page. This test builds each bridge's link from a
sample event and matches its path against the ``fullPath`` entries of the generated
TanStack route tree, the file the router is built from. Deliberately static on the
frontend side: ``re`` over ``routeTree.gen.ts``, no Node toolchain.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from .. import (
    agent_execution_bridge_handler,
    comment_mention_bridge_handler,
    downloads_bridge_handler,
    entity_views_bridge_handler,
    integration_authorization_bridge_handler,
    pipeline_bridge_handler,
    reviews_bridge_handler,
)

_REPO_ROOT = Path(__file__).resolve().parents[4]
_ROUTE_TREE = _REPO_ROOT / "frontend/src/routeTree.gen.ts"


def _route_patterns() -> list[re.Pattern[str]]:
    text = _ROUTE_TREE.read_text(encoding="utf-8")
    full_paths = set(re.findall(r"fullPath: '([^']+)'", text))
    patterns = []
    for full in full_paths:
        # `/review/` (an index route) serves `/review` too; `$param` is one segment.
        body = full.rstrip("/") or "/"
        regex = re.sub(r"\\\$[A-Za-z_][A-Za-z0-9_]*", "[^/]+", re.escape(body))
        patterns.append(re.compile(f"^{regex}/?$"))
    return patterns


def _links() -> list[tuple[str, str | None]]:
    return [
        ("reviews", reviews_bridge_handler._action_url({"review_id": "rev_1"})),
        ("pipelines", pipeline_bridge_handler._action_url({"pipeline_id": "pipe-1"})),
        (
            "agent executions",
            agent_execution_bridge_handler._action_url({"execution_id": "exec-1"}),
        ),
        ("downloads", downloads_bridge_handler._action_url("job-1")),
        (
            "entity views",
            entity_views_bridge_handler._action_url({"entity_type_id": "person"}),
        ),
        ("integration reconnect", integration_authorization_bridge_handler.RECONNECT_PATH),
        (
            "asset comment",
            comment_mention_bridge_handler._deep_link({"kind": "asset", "assetId": "ast-1"}, "c1"),
        ),
        (
            "entity comment",
            comment_mention_bridge_handler._deep_link(
                {"kind": "entity", "entityId": "ent-1"}, "c1"
            ),
        ),
    ]


@pytest.mark.skipif(not _ROUTE_TREE.exists(), reason="frontend route tree not in this checkout")
@pytest.mark.parametrize(("name", "url"), _links(), ids=[name for name, _ in _links()])
def test_deep_link_matches_a_frontend_route(name: str, url: str | None) -> None:
    assert url, f"{name}: bridge built no link for a complete sample event"
    path = urlsplit(url).path
    assert any(p.match(path) for p in _route_patterns()), (
        f"{name}: {path!r} matches no fullPath in frontend/src/routeTree.gen.ts"
    )


def test_review_link_is_the_review_workspace() -> None:
    assert reviews_bridge_handler._action_url({"review_id": "rev_1"}) == "/review/rev_1"


def test_pipeline_link_is_the_canvas() -> None:
    assert pipeline_bridge_handler._action_url({"pipeline_id": "p1"}) == "/workflows/canvas/p1"


def test_entity_comment_link_is_the_entity_page() -> None:
    assert (
        comment_mention_bridge_handler._deep_link({"kind": "entity", "entityId": "ent-1"}, "c1")
        == "/metadata/entities/ent-1?comment=c1"
    )
