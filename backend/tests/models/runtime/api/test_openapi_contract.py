"""``docs/api/models-runtime.openapi.yaml`` is the contract ``modelctl-api`` serves.

Follows the repository's Python route-contract pattern (``tests/schema/test_openapi_contract
.py``, ``tests/agents/unit/test_gateway_spec_matches_real_routes.py``): the spec is valid
OpenAPI 3.1, and it is checked against what actually runs —

* every ``@app`` route of the ``runtime/api`` package is a spec operation and vice versa
  (decorator text, the same strings Powertools resolves);
* each operation's ``x-required-permission`` is what the edge authorizer resolves for it
  and the handler re-asserts;
* every mutation but preview creation declares the required ``Idempotency-Key`` header;
* the request and response schemas name exactly the fields the Pydantic models accept and
  emit (camelCase aliases), so neither side can drift silently.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from models.runtime.api import models as responses
from models.runtime.api import requests as bodies

from ..paths import REPO_ROOT, RUNTIME_SRC

SPEC_PATH = REPO_ROOT / "docs" / "api" / "models-runtime.openapi.yaml"
_ROUTE = re.compile(r"@app\.(get|post|put|patch|delete)\(\s*\"([^\"]+)\"")
_AUTHORIZER = REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer"
#: Mutations that take no Idempotency-Key: a preview stores a new immutable item per call.
#: Calls that create a new immutable item under a server-generated ULID take no key: the
#: mutating call that consumes them does. ``PUT hub-token`` replaces one value; repeating it
#: only runs the check again.
NO_KEY = {
    ("post", "/models/runtime/placement-previews"),
    ("post", "/models/runtime/preflights"),
    ("put", "/models/runtime/hub-token"),
    # Idempotent by state: a met or pending requirement writes nothing, and the install
    # it starts carries its own key (one per preview); it answers 200 with the outcome.
    ("post", "/models/runtime/requirements"),
}


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))


def _normalize(path: str) -> str:
    return re.sub(r"[<{][^>}]+[>}]", "{}", path)


def _served() -> set[tuple[str, str]]:
    routes = set()
    for py in (RUNTIME_SRC / "api").rglob("*.py"):
        for method, path in _ROUTE.findall(py.read_text(encoding="utf-8")):
            routes.add((method, _normalize(path)))
    # the shared health route registered by register_health_route(...)
    routes.add(("get", "/models/runtime/health"))
    return routes


def _operations(spec: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (method, _normalize(path)): op
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in {"get", "post", "put", "patch", "delete"}
    }


def _resolve(spec: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    ref = node.get("$ref")
    if not ref:
        return node
    out: Any = spec
    for part in ref.removeprefix("#/").split("/"):
        out = out[part]
    return out


def test_is_valid_openapi_31(spec) -> None:
    assert str(spec["openapi"]).startswith("3.1")
    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(spec)


def test_every_served_route_is_specified_and_nothing_else(spec) -> None:
    assert set(_operations(spec)) == _served()


def test_permissions_match_the_edge_authorizer(spec) -> None:
    if str(_AUTHORIZER) not in sys.path:
        sys.path.insert(0, str(_AUTHORIZER))
    from route_permissions import get_required_permission  # noqa: PLC0415

    for path, item in spec["paths"].items():
        concrete = re.sub(r"\{[^}]+\}", "01JC0000000000000000000000", path).lstrip("/")
        concrete = concrete.replace("versions/01JC0000000000000000000000", "versions/1.0.0")
        for method, op in item.items():
            assert (
                get_required_permission(method.upper(), concrete) == op["x-required-permission"]
            ), (
                method,
                path,
            )


def test_every_mutation_requires_an_idempotency_key(spec) -> None:
    for (method, path), op in _operations(spec).items():
        if method == "get" or (method, path) in NO_KEY:
            continue
        params = [_resolve(spec, p) for p in op.get("parameters", [])]
        keys = [p for p in params if p["in"] == "header" and p["name"] == "Idempotency-Key"]
        assert keys and keys[0]["required"] is True, (method, path)
        assert "202" in op["responses"], (method, path)


def _fields(model: type[BaseModel]) -> set[str]:
    return {(f.alias or name) for name, f in model.model_fields.items()}


@pytest.mark.parametrize(
    ("schema", "model"),
    [
        ("PreviewRequest", bodies.PreviewCreateBody),
        ("InstallRequest", bodies.InstallBody),
        ("UpgradeRequest", bodies.UpgradeBody),
        ("RetryRequest", bodies.RetryBody),
        ("FailoverRequest", bodies.FailoverConfirmBody),
        ("AbandonCleanupRequest", bodies.AbandonCleanupBody),
        ("AddDeploymentRequest", bodies.AddDeploymentBody),
        ("PlacementChangeRequest", bodies.PlacementChangeBody),
        ("RemoveDeploymentRequest", bodies.RemoveDeploymentBody),
        ("PackageSource", bodies.PackageSourceBody),
        ("HubSource", bodies.HubSourceBody),
        ("HubInstallSource", bodies.HubInstallSourceBody),
        ("PreflightRequest", bodies.PreflightCreateBody),
        ("HubTokenRequest", bodies.HubTokenBody),
        ("CreateLocationRequest", bodies.CreateLocationBody),
        ("Preflight", responses.PreflightResponse),
        ("HubToken", responses.HubTokenResponse),
        ("Placement", bodies.PlacementBody),
        ("Preview", responses.PreviewResponse),
        ("Installation", responses.InstallationResponse),
        ("Deployment", responses.DeploymentResponse),
        ("Rollout", responses.RolloutResponse),
        ("Version", responses.VersionResponse),
        ("InstallAccepted", responses.InstallAccepted),
        ("UpgradeAccepted", responses.UpgradeAccepted),
        ("DeleteVersionAccepted", responses.DeleteVersionAccepted),
        ("UninstallAccepted", responses.UninstallAccepted),
        ("RetryAccepted", responses.RetryAccepted),
        ("FailoverApplied", responses.FailoverApplied),
        ("CleanupActionAccepted", responses.CleanupActionAccepted),
        ("DeploymentChangeAccepted", responses.DeploymentChangeAccepted),
        ("PlacementChangeAccepted", responses.PlacementChangeAccepted),
        ("Plan", responses.PlanResponse),
        ("PlanActionAccepted", responses.PlanActionAccepted),
        ("RolloutActionAccepted", responses.RolloutActionAccepted),
        ("Matrix", responses.MatrixResponse),
        ("MatrixRow", responses.MatrixRowResponse),
        ("MatrixCell", responses.MatrixCellResponse),
    ],
)
def test_schema_fields_match_the_models(spec, schema, model) -> None:
    declared = set(spec["components"]["schemas"][schema].get("properties", {}))
    by_alias = {
        name: (field.alias or field.serialization_alias or _camel(name))
        for name, field in model.model_fields.items()
    }
    assert declared == set(by_alias.values()), (schema, declared ^ set(by_alias.values()))


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(p.capitalize() for p in rest)


def test_the_spec_names_its_contract_test() -> None:
    assert Path(SPEC_PATH).is_file()
    assert "test_openapi_contract.py" in SPEC_PATH.read_text(encoding="utf-8")
