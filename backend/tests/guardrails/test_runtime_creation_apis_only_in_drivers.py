"""Guardrail: only a registered, installable driver may create runtime model resources.

Runtime models design rule: "CI also fails if any code outside
a registered ``experimental`` or ``accepted`` driver calls a runtime ``Create*`` API".

WHY
---
A driver is the only code that turns a Deployment into platform resources, and
the registry is the only place a driver is declared. A SageMaker endpoint or a
Lambda function created anywhere else bypasses the registry's acceptance states, the
capability policy, deterministic ``{prefix}-{env}-model-`` naming and the driver's
registry-before-create teardown contract (AGENTS.md backend rule 17) all at once — and
nothing at runtime would notice.

WHAT IT CHECKS
--------------
Every Python file under ``backend/src/models/`` is parsed (AST, like
``test_runtime_resources_are_registered.py``). A reference to any method in
:data:`RUNTIME_CREATION_APIS` — a call ``x.create_endpoint(...)``, a bound-method
reference ``f = x.create_endpoint`` or a ``getattr(x, "create_endpoint")`` — is a
violation unless the file lives inside the package of a driver whose registry entry is
``experimental`` or ``accepted``. That allowlist is **derived from the production
registry's** ``control_adapter`` paths, never written here, so registering a driver is
the only way to gain the right and demoting one takes it away. The registry is read as
YAML rather than through ``models.runtime.driver_registry``: the guardrail suite shares one
process with suites that put a bare ``models`` module on ``sys.path``, and the registry's own
parser is pinned by ``tests/models/runtime/test_registry_ci.py``.

TypeScript under ``backend/src/models/`` (the Models Service) is scanned too, for the
AWS SDK v3 command classes of the same APIs: it never creates runtime resources.
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
from typing import Any

import yaml

# backend/tests/guardrails/<this file> -> parents[3] is the repo root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
MODELS_SRC = REPO_ROOT / "backend" / "src" / "models"
RUNTIME_SRC = MODELS_SRC / "runtime"
REGISTRY = REPO_ROOT / "extensions" / "model-runtime-drivers" / "registry.yaml"

#: boto3 methods that create a runtime model resource (SageMaker model, endpoint config
#: and endpoint, their autoscaling, Lambda functions and aliases, and alarms).
RUNTIME_CREATION_APIS: frozenset[str] = frozenset(
    {
        "create_model",
        "create_endpoint_config",
        "create_endpoint",
        "register_scalable_target",
        "put_scaling_policy",
        "create_function",
        "create_alias",
        "put_metric_alarm",
    }
)

#: The AWS SDK v3 (TypeScript) command class for each API above.
_TS_COMMANDS = re.compile(
    r"\b(CreateModel|CreateEndpointConfig|CreateEndpoint|RegisterScalableTarget|"
    r"PutScalingPolicy|CreateFunction|CreateAlias|PutMetricAlarm)Command\b"
)

INSTALLABLE = ("experimental", "accepted")
_SKIP_PARTS = frozenset({"__pycache__", "node_modules", "dist", ".venv", "tests"})


def registry_entries(registry_path: pathlib.Path = REGISTRY) -> list[dict[str, Any]]:
    data = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    entries = data.get("drivers") if isinstance(data, dict) else None
    assert isinstance(entries, list) and entries, f"{registry_path} lists no drivers"
    return entries


def driver_package(entry: dict[str, Any]) -> pathlib.Path | None:
    """The package directory ``entry["control_adapter"]`` names, if it is in this repo.

    A leading ``.`` is relative to ``backend/src/models/runtime``; the test-only
    registry's absolute ``tests.…`` adapters are not production code and grant nothing.
    """
    adapter = entry.get("control_adapter")
    if not adapter:
        return None
    module = str(adapter).partition(":")[0]
    if not module.startswith("."):
        return None
    return RUNTIME_SRC.joinpath(*module.lstrip(".").split("."))


def allowed_packages(registry_path: pathlib.Path = REGISTRY) -> frozenset[pathlib.Path]:
    return frozenset(
        pkg
        for entry in registry_entries(registry_path)
        if entry.get("acceptance") in INSTALLABLE and (pkg := driver_package(entry)) is not None
    )


def creation_references(source: str) -> list[tuple[int, str]]:
    """``(line, api)`` for every reference to a runtime creation API in ``source``."""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in RUNTIME_CREATION_APIS:
            hits.append((node.lineno, node.attr))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in RUNTIME_CREATION_APIS
        ):
            hits.append((node.lineno, node.args[1].value))
    return sorted(hits)


def _sources(suffix: str) -> list[pathlib.Path]:
    """Files under ``backend/src/models``; ``node_modules`` and build output are pruned."""
    out = []
    for root, dirs, files in os.walk(MODELS_SRC):
        dirs[:] = [d for d in dirs if d not in _SKIP_PARTS]
        out += [pathlib.Path(root) / f for f in files if f.endswith(suffix)]
    return sorted(out)


def _inside(path: pathlib.Path, packages: frozenset[pathlib.Path]) -> bool:
    return any(pkg == path.parent or pkg in path.parents for pkg in packages)


def violations() -> list[str]:
    packages = allowed_packages()
    out = []
    for path in _sources(".py"):
        if _inside(path, packages):
            continue
        for line, api in creation_references(path.read_text(encoding="utf-8")):
            out.append(f"{path.relative_to(REPO_ROOT)}:{line} {api}")
    for path in _sources(".ts"):
        for i, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for match in _TS_COMMANDS.finditer(text):
                out.append(f"{path.relative_to(REPO_ROOT)}:{i} {match.group(0)}")
    return out


# ---------------------------------------------------------------------------
# The invariant
# ---------------------------------------------------------------------------


def test_only_installable_drivers_create_runtime_resources() -> None:
    found = violations()
    assert not found, (
        "runtime model resources may be created only by a registered experimental or "
        "accepted driver. Move the call into the driver's package under "
        "backend/src/models/runtime/drivers/<id>/ (and register the driver), or remove it:"
        "\n  " + "\n  ".join(found)
    )


# ---------------------------------------------------------------------------
# Guardrail integrity: it scans real code, finds what it should, and its allowlist
# comes from the registry
# ---------------------------------------------------------------------------


def test_the_scan_covers_the_models_tree() -> None:
    names = {p.relative_to(MODELS_SRC).as_posix() for p in _sources(".py")}
    assert "runtime/driver_registry.py" in names
    assert "runtime/drivers/sagemaker_async/__init__.py" in names
    assert any(n.startswith("workers/") for n in names)
    assert _sources(".ts"), "no TypeScript scanned under backend/src/models"


def test_the_allowlist_is_the_installable_registry_drivers() -> None:
    assert allowed_packages() == {
        RUNTIME_SRC / "drivers" / "sagemaker_async",
        RUNTIME_SRC / "drivers" / "lambda_container",
    }


def test_a_planned_or_future_driver_grants_nothing(tmp_path: pathlib.Path) -> None:
    text = REGISTRY.read_text(encoding="utf-8")
    for state in ("experimental", "accepted"):
        text = text.replace(f"acceptance: {state}", "acceptance: planned")
    demoted = tmp_path / "registry.yaml"
    demoted.write_text(text, encoding="utf-8")
    assert "acceptance: experimental" not in text and "acceptance: accepted" not in text
    assert allowed_packages(demoted) == frozenset()


def test_the_test_registry_grants_nothing_in_production_code() -> None:
    test_registry = REPO_ROOT / "backend" / "tests" / "models" / "runtime" / "fixtures"
    (entry,) = registry_entries(test_registry / "registry.yaml")
    assert entry["id"] == "fake-local" and entry["acceptance"] == "accepted"
    assert driver_package(entry) is None


def test_every_reference_shape_is_found() -> None:
    source = (
        "def f(sm, lam, aas, cw):\n"
        "    sm.create_model(ModelName='x')\n"
        "    create = sm.create_endpoint\n"
        "    getattr(lam, 'create_function')(FunctionName='y')\n"
        "    self.client.create_alias(Name='live')\n"
        "    aas.register_scalable_target()\n"
        "    aas.put_scaling_policy()\n"
        "    cw.put_metric_alarm()\n"
        "    sm.create_endpoint_config()\n"
        "    sm.describe_endpoint(EndpointName='ok')\n"
    )
    found = {api for _, api in creation_references(source)}
    assert found == RUNTIME_CREATION_APIS


def test_a_typescript_command_is_found() -> None:
    assert _TS_COMMANDS.search("await sm.send(new CreateEndpointCommand({}))")
    assert not _TS_COMMANDS.search("new DescribeEndpointCommand({})")
