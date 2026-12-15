"""Guardrail: one base URL, not fifteen.

Every internal service-to-service call in this platform targets the same shared
API Gateway on the same deployment and stage; only the path differs. There was
once a variable per destination — ``ASSET_SERVICE_URL``, ``SCHEMA_SERVICE_ENDPOINT``,
``PIPELINES_SERVICE_ENDPOINT``, ``USERS_API_URL``, ``TEAMS_API_URL`` and eleven
more — each carrying the identical value, each resolved separately in CDK, and
validated nowhere. Adding a cross-service call meant inventing a sixteenth name.

Consolidating them was the easy part. The hard part is that the *next*
cross-service call also uses the one base URL, because "reuse
PLATFORM_API_BASE_URL and add a ServicePaths entry" is a step a reviewer has to
notice is missing. This test removes the need to notice.

Platform code must read the base URL through ``shared_utilities.service_urls``
(or the node middleware's ``service_urls``) and name a **path**, not a
deployment variable.

The two sanctioned exceptions are asserted, not assumed:

* ``infra/stacks/pipelines_service_stack.py`` and the pipelines deploy worker
  inject the legacy names into runtime-provisioned NODE Lambdas.
* ``backend/src/connectors/infra/connector_plans.py`` does the same for runtime
  provisioned CONNECTOR Lambdas.

Both exist because published artifacts under ``extensions/**/<version>/`` are
immutable and pinned to those names; both derive every value from the single
base URL rather than resolving anything new.

"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

#: Names that must never reappear as a deployment variable in platform code.
FORBIDDEN_ENV_NAMES = (
    "ASSET_SERVICE_URL",
    "MODELS_SERVICE_URL",
    "NODES_SERVICE_URL",
    "INDEXES_SERVICE_URL",
    "INTEGRATIONS_SERVICE_URL",
    "SCHEMA_SERVICE_ENDPOINT",
    "PIPELINES_SERVICE_ENDPOINT",
    "PROMPT_SERVICE_ENDPOINT",
    "PROMPTS_SERVICE_ENDPOINT",
    "AGENTS_SERVICE_ENDPOINT",
    "API_GATEWAY_ENDPOINT",
    "PLATFORM_API_URL",
    "USERS_API_URL",
    "TEAMS_API_URL",
    "CONNECTORS_API_URL",
    "INTEGRATIONS_API_URL",
)

#: Trees that are platform-owned and must be clean.
SEARCH_ROOTS = (
    REPO_ROOT / "backend" / "src",
    REPO_ROOT / "infra" / "stacks",
    REPO_ROOT / "infra" / "constructs",
    REPO_ROOT / "layers" / "shared-utilities",
)

#: Files allowed to mention the legacy names, with the reason each is exempt.
#: Paths are repo-relative POSIX strings.
ALLOWED_FILES: dict[str, str] = {
    # Runtime provisioning of immutable published artifacts (see module docstring).
    "infra/stacks/pipelines_service_stack.py": "injects legacy names into node Lambdas",
    "backend/src/pipelines/workers/deploy_pipeline/handler.py": (
        "passes legacy names through to node Lambdas"
    ),
    "backend/src/connectors/infra/connector_plans.py": (
        "injects legacy names into connector Lambdas"
    ),
    # The consolidation itself documents what it replaced.
    "layers/shared-utilities/python/shared_utilities/service_urls.py": (
        "documents the names it replaced"
    ),
    "backend/src/models/infra/service-urls.ts": "documents the names it replaced",
}

SEARCH_EXTENSIONS = {".py", ".ts", ".js"}

_PATTERN = re.compile("|".join(re.escape(name) for name in FORBIDDEN_ENV_NAMES))


def _candidate_files() -> list[Path]:
    files: list[Path] = []
    for root in SEARCH_ROOTS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in SEARCH_EXTENSIONS:
                continue
            parts = set(path.parts)
            if "__pycache__" in parts or "node_modules" in parts:
                continue
            files.append(path)
    return files


def test_no_per_service_url_env_vars_in_platform_code():
    """Platform code names a ServicePath, never a per-destination env var."""
    violations: list[str] = []

    for path in _candidate_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in ALLOWED_FILES:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        found = sorted(set(_PATTERN.findall(content)))
        if found:
            violations.append(f"{rel}: {', '.join(found)}")

    assert not violations, (
        "Per-service URL env vars are consolidated into PLATFORM_API_BASE_URL.\n"
        "Read the base URL via shared_utilities.service_urls (or the node "
        "middleware's service_urls) and add a ServicePaths entry for the "
        "destination instead of a new deployment variable.\n"
        "Offending files:\n  " + "\n  ".join(violations)
    )


def test_allowlisted_files_still_exist():
    """A stale allowlist entry silently weakens the check above."""
    missing = [rel for rel in ALLOWED_FILES if not (REPO_ROOT / rel).exists()]
    assert not missing, (
        "These files are allowlisted in test_no_per_service_url_env_vars_in_platform_code "
        f"but no longer exist; drop the entries: {missing}"
    )


def test_allowlisted_provisioners_derive_from_the_single_base_url():
    """The sanctioned exceptions must not resolve a URL of their own.

    Injecting a legacy name is acceptable only while it is *derived* from the one
    base URL. If one of these files started reading a per-service variable out of
    its own environment again, the consolidation would be undone in the one place
    this test permits the old names to appear.
    """
    for rel in (
        "backend/src/pipelines/workers/deploy_pipeline/handler.py",
        "backend/src/connectors/infra/connector_plans.py",
    ):
        content = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "PLATFORM_API_BASE_URL" in content, (
            f"{rel} injects legacy per-service URL names but never references "
            "PLATFORM_API_BASE_URL, so those values are no longer derived from "
            "the single base URL."
        )


def test_platform_api_base_url_keeps_the_stage():
    """``PLATFORM_API_BASE_URL`` must carry the ``/v1`` stage the SSM value has.

    Every consumer resolves it through ``shared_utilities.service_urls``, which
    appends a **bare** resource path (``service_url(ServicePaths.SCHEMAS)`` ->
    ``.../v1/schemas``). So the variable has to be the full invoke URL.

    ``asset_service_stack`` and ``entity_service_stack`` both assigned a
    ``Fn.select(0, Fn.split("/v1", endpoint))`` root to it — a leftover from the
    per-service ``SCHEMA_SERVICE_ENDPOINT`` variable, whose callers appended the
    stage themselves. The result was silent and expensive: stage-less, every
    service-to-service call from those two Lambdas resolved to an unmatched route
    and API Gateway answered **403 before the authorizer ran**. Nothing 500ed and
    no alarm fired, because both call sites are deliberately fail-closed — so the
    namespace-config resolve degraded, every segment write landed as ``candidate``
    with ``gateReason: degraded_namespace_resolve`` and could never reach
    production, and the marker-bar lane list quietly fell back to derived labels,
    groups and order. Caught only by reading the deployed env vars.

    Stripping the stage IS correct for the legacy per-service node-Lambda names
    (the published node middleware appends ``/v1/...`` itself), which is why
    ``pipelines_service_stack`` strips for those and passes the full endpoint
    here. This test pins the distinction rather than banning the strip.
    """
    violations: list[str] = []
    stripped_root = re.compile(
        r"^\s*(\w+)\s*=\s*Fn\.select\(\s*0\s*,\s*Fn\.split\(\s*[\"']/v1[\"']"
    )
    assignment = re.compile(r"PLATFORM_API_BASE_URL\s*:\s*([\w.\[\]\"']+)")

    for path in sorted((REPO_ROOT / "infra").rglob("*.py")):
        parts = set(path.parts)
        if "__pycache__" in parts or "tests" in parts or ".venv" in parts:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        if "PLATFORM_API_BASE_URL" not in content:
            continue
        stripped_names = {
            m.group(1) for line in content.splitlines() if (m := stripped_root.match(line))
        }
        if not stripped_names:
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        for assigned in assignment.findall(content):
            bare = assigned.lstrip("self.").strip("\"'")
            if bare in stripped_names or assigned.strip("\"'") in stripped_names:
                violations.append(f"{rel}: PLATFORM_API_BASE_URL = {assigned}")

    assert not violations, (
        "PLATFORM_API_BASE_URL must be the FULL invoke URL including the /v1 "
        "stage — service_urls appends a bare resource path, so a stage-less base "
        "URL makes every internal call an unmatched route (403 before the "
        "authorizer). Pass the SSM endpoint through unmodified; strip /v1 only "
        "for the legacy node-Lambda variables.\n"
        "Offending assignments:\n  " + "\n  ".join(violations)
    )
