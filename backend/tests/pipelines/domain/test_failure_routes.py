"""``domain.failure_routes`` — the failure-path plan and its catalog assumptions."""

from __future__ import annotations

import json
from pathlib import Path

from domain.failure_routes import FAILURE_HANDLE, plan_failure_routes

_NODES = Path(__file__).resolve().parents[4] / "extensions" / "nodes"


def test_every_error_output_in_the_catalog_is_named_failure() -> None:
    # The compiler has no catalog and recognises a failure edge by handle name.
    for manifest in _NODES.glob("*/*/node-manifest.json"):
        for output in json.loads(manifest.read_text())["connections"].get("outputs") or []:
            if "error" in (output.get("kinds") or []):
                assert output["name"] == FAILURE_HANDLE, manifest


def test_every_output_named_failure_is_a_failure_path() -> None:
    # Two released manifests mis-declare `failure` as data/any; their handlers
    # still raise on failure and never return on that handle, so treating the
    # handle as a failure path is correct for every version.
    for manifest in _NODES.glob("*/*/node-manifest.json"):
        names = [o["name"] for o in json.loads(manifest.read_text())["connections"]["outputs"]]
        if FAILURE_HANDLE not in names:
            continue
        for handler in (manifest.parent / "src").glob("*.py"):
            assert f'routing_key="{FAILURE_HANDLE}"' not in handler.read_text(), handler


def _plan(ids: str, edges: str, routers: str = "", **kwargs):
    triples = []
    for e in edges.split():
        source, rest = e.split(">")
        handle, _, target = rest.rpartition(":")
        triples.append((source, handle, target))
    return plan_failure_routes(ids.split(), triples, set(routers.split()), **kwargs)


def test_simple_route() -> None:
    plan = _plan("a f h", "a>:f f>failure:h")
    assert plan.chains == {"f": ("h",)}
    assert plan.handler_ids == {"h"}


def test_chain_is_topological() -> None:
    plan = _plan("f p q r", "f>failure:p p>:r f>failure:q q>:r")
    assert plan.chains["f"][-1] == "r"
    assert set(plan.chains["f"]) == {"p", "q", "r"}


def test_reasons() -> None:
    assert _plan("f h n", "f>failure:h n>:h").unsupported[0].reason == "joins_success"
    assert _plan("f h", "f>failure:h", unroutable={"f"}).unsupported[0].reason == "source_kind"
    assert _plan("f h", "f>failure:h", routers="h").unsupported[0].reason == "router"
    assert _plan("f h", "f>failure:h", multi_state={"h"}).unsupported[0].reason == "handler_kind"
    shared = _plan("f g h", "f>failure:h g>failure:h")
    assert {u.reason for u in shared.unsupported} == {"shared"}
    assert _plan("f h i", "f>failure:h h>failure:i").unsupported[0].reason == "fails_itself"


def test_no_failure_edges() -> None:
    plan = _plan("a b", "a>:b")
    assert plan.is_supported and plan.chains == {}
