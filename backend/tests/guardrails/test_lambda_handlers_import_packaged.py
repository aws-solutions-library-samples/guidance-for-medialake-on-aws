"""Guardrail: every Lambda handler of the Collections change imports under the PACKAGED layout.

The suites resolve ``workers.x``, ``api.x`` or ``collections.x`` because ``backend/src`` and
the domain directories sit on ``sys.path``. At ``/var/task`` none of those exist: the asset
root (the handler's own directory) is the top level, and the layers add ``/opt/python``
(``shared_utilities``, and for a domain layer ``domain`` and ``infra`` built from the
``[tool.domain-layer] sources`` of ``layers/domain-<name>/pyproject.toml``, the rule
``scripts/lint-lambda-packaging.py`` assumes). A handler importing through a directory above
its asset root dies with ``ImportModuleError`` while every unit test passes; this shipped for
the saved-match workers.

Each handler is imported in a fresh interpreter whose ``sys.path`` holds only the asset root,
a simulated ``/opt/python`` and site-packages. A missing THIRD-PARTY module (layers that are
not simulated, e.g. opensearch) is not a failure; a missing first-party name is.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tomllib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
SRC = REPO / "backend/src"

#: asset root (relative to backend/src) -> (handler module, domain layer or None)
_HANDLERS: dict[str, tuple[str, str | None]] = {}


def _add(root: str, module: str = "handler", layer: str | None = None) -> None:
    _HANDLERS[root] = (module, layer)


for _w in (
    "indexer",
    "relay",
    "path_rewrite",
    "saved_match",
    "lifecycle",
    "purge",
    "erasure_sweeper",
):
    _add(f"collections/workers/{_w}", layer="collections")
_add("collections/api", layer="collections")
_add("search/api", layer="search")
for _w in (
    "saved_match",
    "backfill_saved_match",
    "register_saved_match",
    "reregister_saved_matches",
):
    _add(f"search/workers/{_w}", layer="search")
_add("entities/api", layer="entities")
_add("entities/workers/collection_ids", layer="entities")
_add("entities/workers/graph_sync", layer="entities")
_add("assets/workers/collection_ids", layer="assets")
_add("auth/workers/collection_access")
_add("auth/workers/tenant_erasure")
_add("auth/custom_authorizer")
_add("notifications", module="collection_grants_bridge_handler")
_add("webhooks/api", layer="webhooks")
_add("webhooks/ingress", layer="webhooks")
_add("webhooks/workers/events", layer="webhooks")
# Bundled whole (``entry="backend/src/mcp_oauth_front"``) and deployed as ``api.handler.handler``.
_add("mcp_oauth_front", module="api.handler")

_FIRST_PARTY = {
    "workers", "api", "collections", "search", "entities", "auth", "assets", "notifications",
    "pipelines", "custom_authorizer", "backend", "routes", "tests", "webhooks", "mcp_oauth_front",
}  # fmt: skip

_PROBE = r"""
import importlib, json, sys
root, opt, repo, module = sys.argv[1:5]
sys.path[:] = [root, opt] + [
    p for p in sys.path
    if p and ("site-packages" in p or not (p.startswith(repo + "/backend") or p.startswith(repo + "/layers")))
    and p not in (root, opt)
]
try:
    importlib.import_module(module)
    print(json.dumps({"ok": True}))
except ModuleNotFoundError as exc:
    print(json.dumps({"ok": False, "missing": exc.name or "", "msg": str(exc)}))
except ImportError as exc:
    print(json.dumps({"ok": False, "missing": "", "msg": str(exc)}))
"""


def _opt_python(tmp: pathlib.Path, layer: str | None) -> pathlib.Path:
    opt = tmp / "opt-python"
    opt.mkdir()
    (opt / "shared_utilities").symlink_to(REPO / "layers/shared-utilities/python/shared_utilities")
    if layer:
        cfg = tomllib.loads((REPO / f"layers/domain-{layer}/pyproject.toml").read_text())
        for source in cfg["tool"]["domain-layer"]["sources"]:
            dst = opt / pathlib.Path(source["dst"]).relative_to("python")
            dst.symlink_to(REPO / source["src"])
    return opt


@pytest.mark.parametrize("root", sorted(_HANDLERS))
def test_handler_imports_under_the_packaged_layout(root: str, tmp_path: pathlib.Path) -> None:
    module, layer = _HANDLERS[root]
    asset = SRC / root
    handler_file = asset / (module.replace(".", "/") + ".py")
    assert handler_file.is_file(), f"handler moved: {handler_file}"
    opt = _opt_python(tmp_path, layer)
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE, str(asset), str(opt), str(REPO), module],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": "/usr/bin:/bin",
            "AWS_DEFAULT_REGION": "us-east-1",
            "POWERTOOLS_SERVICE_NAME": "t",
        },
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    if result["ok"]:
        return
    missing = (result["missing"] or "").split(".")[0]
    if (
        missing
        and missing not in _FIRST_PARTY
        and missing not in {"domain", "infra", "shared_utilities"}
    ):
        pytest.skip(f"third-party module not installed here: {missing}")
    pytest.fail(
        f"{root}/{module}.py cannot be imported at /var/task: {result['msg']}. "
        "Import flat siblings (try/except ImportError for the suite layout)."
    )
