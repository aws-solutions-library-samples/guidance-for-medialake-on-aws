"""The CDK app builds nothing on the machine that runs ``cdk deploy``.

Customers deploy from a workstation with Python, Node.js and the CDK CLI, and no Docker.
Lambda layers, pipeline nodes, connectors, container images and the frontend are built by
CodeBuild during the deploy; the app only zips source directories (``Code.from_asset``)
and uploads them. These constructs would move a build onto the workstation, so non-test
``infra/`` code must not use them. ``test_deploy_time_contracts.py`` also checks the
synthesized asset manifests for Docker image assets.
"""

from __future__ import annotations

import ast
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]

#: Names whose use means CDK builds or bundles something locally (usually in Docker).
LOCAL_BUILD_NAMES = {
    "DockerImageAsset",
    "TarballImageAsset",
    "BundlingOptions",
    "ILocalBundling",
    "PythonFunction",
    "PythonLayerVersion",
    "NodejsFunction",
    "GoFunction",
    "from_image_asset",
    "from_docker_build",
    "from_tarball",
}

#: Files allowed to start a subprocess at synth, and why.
SUBPROCESS_ALLOWED = {
    # Runs `git rev-parse` / `git status` to record the deployed source revision.
    "config/source_info.py",
    # Runs `node` on the repository's own Space sync script, which copies Space folders and
    # uses Node.js built-ins only; it installs and builds nothing.
    "space_sync.py",
}

_SKIP_PARTS = {".venv", "tests", "cdk.out", "__pycache__", "node_modules"}


def _app_files() -> list[Path]:
    return [
        path
        for path in INFRA.rglob("*.py")
        if not set(path.relative_to(INFRA).parts) & _SKIP_PARTS
        and not path.name.startswith("test_")
        # Lambda handler sources are packaged, not executed at synth.
        and path.name not in {"handler.py", "index.py"}
        and "provisioner" not in path.parts
        and "custom_resources" not in path.parts
    ]


def _names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.alias):
            names.add(node.name.rsplit(".", 1)[-1])
    return names


def test_the_scan_sees_the_app():
    assert len(_app_files()) > 100


def test_no_construct_builds_on_the_deploying_machine():
    offenders = []
    for path in _app_files():
        hits = _names(ast.parse(path.read_text(encoding="utf-8"))) & LOCAL_BUILD_NAMES
        if hits:
            offenders.append(f"{path.relative_to(INFRA)}: {sorted(hits)}")
    assert not offenders, (
        "These would build on the deploying machine (often needing Docker). Build the "
        "artifact in CodeBuild during the deploy instead:\n  " + "\n  ".join(offenders)
    )


def test_only_allowed_files_start_subprocesses_at_synth():
    offenders = []
    for path in _app_files():
        rel = path.relative_to(INFRA).as_posix()
        if rel in SUBPROCESS_ALLOWED:
            continue
        names = _names(ast.parse(path.read_text(encoding="utf-8")))
        if "subprocess" in names or "system" in names and "os" in names:
            offenders.append(rel)
    assert not offenders, (
        "Synth-time code starts a process here. A deploy must not depend on tools beyond "
        "Python, Node.js and the CDK CLI; move the work into CodeBuild, or add the file "
        "to SUBPROCESS_ALLOWED with the reason:\n  " + "\n  ".join(offenders)
    )
