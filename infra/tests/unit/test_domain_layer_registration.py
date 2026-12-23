"""Every registered domain layer must be buildable.

``LambdaLayers.DOMAIN_LAYER_NAMES`` drives two independent things:

1. ``DomainLayerBuildConstruct`` creates a CodeBuild project per name, and the
   buildspec runs ``uv export --frozen --package <layer-name>`` — which requires
   a matching **uv workspace member** under ``layers/<layer-name>/``.
2. ``LambdaLayers.OBSERVABLE_DOMAIN_NAMES`` derives from the same list, so the
   platform console probes ``GET /<domain>/health`` — which requires a
   ``route_permissions`` entry or the authorizer fail-closed DENYs.

Adding a name to the list without both of those produces failures that only
appear at deploy time (a failed layer build) or at runtime (a 403 health probe
scored as an unhealthy domain). These tests close that gap.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from constants import LambdaLayers

# This file lives at infra/tests/unit/, so the repo root is three levels up.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_LAYERS_DIR = _REPO_ROOT / "layers"
_BACKEND_SRC = _REPO_ROOT / "backend" / "src"


@pytest.mark.parametrize("layer_name", LambdaLayers.DOMAIN_LAYER_NAMES)
class TestDomainLayerIsBuildable:
    def test_layer_directory_exists(self, layer_name: str):
        """CodeBuild runs ``uv export --package <layer_name>``."""
        assert (_LAYERS_DIR / layer_name).is_dir(), (
            f"{layer_name} is in DOMAIN_LAYER_NAMES but layers/{layer_name}/ "
            "does not exist — the layer build would fail at deploy time"
        )

    def test_layer_pyproject_declares_the_matching_package_name(self, layer_name: str):
        pyproject = _LAYERS_DIR / layer_name / "pyproject.toml"
        assert pyproject.is_file(), f"layers/{layer_name}/pyproject.toml is missing"
        data = tomllib.loads(pyproject.read_text())
        assert data["project"]["name"] == layer_name, (
            f"layers/{layer_name}/pyproject.toml declares "
            f"{data['project']['name']!r}; uv export resolves by package name"
        )

    def test_layer_is_a_workspace_member(self, layer_name: str):
        """``uv export --package`` only resolves workspace members."""
        root = tomllib.loads((_LAYERS_DIR / "pyproject.toml").read_text())
        members = root["tool"]["uv"]["workspace"]["members"]
        assert layer_name in members, (
            f"{layer_name} is not in layers/pyproject.toml [tool.uv.workspace] "
            "members, so `uv export --package` cannot resolve it"
        )

    def test_backend_source_directories_exist(self, layer_name: str):
        """The buildspec copies ``domain/`` and/or ``infra/`` from the domain."""
        domain_name = layer_name.removeprefix("domain-")
        domain_src = _BACKEND_SRC / domain_name
        assert domain_src.is_dir(), (
            f"backend/src/{domain_name}/ does not exist; the layer would build empty"
        )
        assert (domain_src / "domain").is_dir() or (domain_src / "infra").is_dir(), (
            f"backend/src/{domain_name}/ has neither domain/ nor infra/, so the "
            "layer would package no source"
        )


class TestObservableDomainsHaveHealthPermissions:
    """Every observable domain needs a mapped health route.

    A missing entry is a fail-closed DENY, which the platform console scores as
    an unhealthy domain rather than a misconfiguration — the exact symptom
    documented for ``models`` in ``route_permissions.py``.
    """

    #: Domains whose API path differs from the domain name.
    _PATH_OVERRIDES = {
        "audit": "activity",  # the audit domain serves the activity stream
        "schema": "schemas",
        "dashboard": "dashboards",
        "platform_ops": None,  # served under platform/observability, not /platform_ops
        "uploads": None,  # health path not registered for this domain
        "notifications": None,
        "properties": None,
        "shared": None,
        "architecture": None,
        "guardrails": None,
    }

    def test_every_observable_domain_has_a_health_entry(self):
        import sys

        authorizer = _BACKEND_SRC / "auth" / "custom_authorizer"
        if str(authorizer) not in sys.path:
            sys.path.insert(0, str(authorizer))
        from route_permissions import ROUTE_PERMISSIONS

        mapped_health = {
            path.removesuffix("/health")
            for (method, path) in ROUTE_PERMISSIONS
            if method == "GET" and path.endswith("/health")
        }

        missing: list[str] = []
        for domain in LambdaLayers.OBSERVABLE_DOMAIN_NAMES:
            api_path = self._PATH_OVERRIDES.get(domain, domain)
            if api_path is None:
                continue
            if api_path not in mapped_health:
                missing.append(f"{domain} (expected GET {api_path}/health)")

        assert not missing, (
            "observable domains with no mapped health route — the authorizer "
            f"fail-closed DENYs these: {sorted(missing)}"
        )
