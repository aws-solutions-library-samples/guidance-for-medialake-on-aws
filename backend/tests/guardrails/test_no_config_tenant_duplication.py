"""Guardrail ("one owner"): no config-service tenant path.

Tenant CRUD/lifecycle is owned solely by the dedicated tenants service
(``backend/src/tenants/``). An earlier cleanup removed the duplicate tenant code that had
drifted into the config service. This guardrail prevents that duplication from
regrowing by asserting, via a source scan of ``backend/src/config``:

* the ``ConfigRepository`` exposes **no** tenant CRUD/lifecycle methods
  (``create_tenant`` / ``get_tenant`` / ``list_tenants`` / ``set_tenant_status`` /
  ``delete_tenant`` / ``update_tenant_*``),
* the dead ``MemberRepository`` class is gone,
* the tenant request/response Pydantic models are gone from ``config/api/models``
  (``TenantResponse`` / ``CreateTenantRequest`` / ``DeleteTenantRequest`` /
  ``AddMemberRequest`` / ``MemberResponse`` …),
* no config route registers a ``/config/tenants*`` (or ``tenants``) route.

``TenantFeatureFlags`` is intentionally NOT forbidden — it is a config-local
value object still used by ``SystemSettingsResponse`` (system-settings surface),
unrelated to tenant CRUD.
"""

from __future__ import annotations

import ast
from pathlib import Path

_CONFIG_SRC = Path(__file__).resolve().parents[2] / "src" / "config"

# Tenant CRUD/lifecycle method names that must NOT reappear on ConfigRepository.
_FORBIDDEN_REPO_METHODS = frozenset(
    {
        "get_tenant",
        "create_tenant",
        "list_tenants",
        "update_tenant_name",
        "update_tenant_limits",
        "update_tenant_features",
        "update_tenant_branding",
        "set_tenant_status",
        "delete_tenant",
    }
)

# Tenant/member request+response models that must NOT reappear in config models.
_FORBIDDEN_MODEL_CLASSES = frozenset(
    {
        "TenantLimits",
        "TenantBranding",
        "TenantResponse",
        "CreateTenantRequest",
        "UpdateTenantRequest",
        "UpdateTenantLimitsRequest",
        "UpdateTenantFeaturesRequest",
        "UpdateTenantBrandingRequest",
        "DeleteTenantRequest",
        "AddMemberRequest",
        "UpdateMemberRoleRequest",
        "MemberResponse",
    }
)


def _class_methods(tree: ast.AST, class_name: str) -> set[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {
                n.name for n in node.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
            }
    return set()


def _class_names(tree: ast.AST) -> set[str]:
    return {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}


def test_config_repository_has_no_tenant_methods():
    repo_path = _CONFIG_SRC / "api" / "repository.py"
    tree = ast.parse(repo_path.read_text())

    methods = _class_methods(tree, "ConfigRepository")
    leaked = methods & _FORBIDDEN_REPO_METHODS
    assert not leaked, f"ConfigRepository must not own tenant methods: {sorted(leaked)}"


def test_config_has_no_member_repository():
    repo_path = _CONFIG_SRC / "api" / "repository.py"
    tree = ast.parse(repo_path.read_text())
    assert "MemberRepository" not in _class_names(tree), (
        "Dead config MemberRepository must stay removed"
    )


def test_config_models_have_no_tenant_models():
    models_path = _CONFIG_SRC / "api" / "models.py"
    tree = ast.parse(models_path.read_text())

    classes = _class_names(tree)
    leaked = classes & _FORBIDDEN_MODEL_CLASSES
    assert not leaked, f"config models must not redefine tenant/member models: {sorted(leaked)}"


def test_no_config_tenants_route_registered():
    routes_dir = _CONFIG_SRC / "api" / "routes"
    offenders: list[str] = []
    for py in routes_dir.glob("*.py"):
        tree = ast.parse(py.read_text())
        for node in ast.walk(tree):
            # Match decorators like @app.get("/tenants...") / @router.post("tenants...")
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr in (
                    "get",
                    "post",
                    "put",
                    "patch",
                    "delete",
                ):
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            stripped = arg.value.strip("/")
                            if stripped == "tenants" or stripped.startswith("tenants/"):
                                offenders.append(f"{py.name}: {arg.value}")
    assert not offenders, f"config service must register no tenant routes: {offenders}"
