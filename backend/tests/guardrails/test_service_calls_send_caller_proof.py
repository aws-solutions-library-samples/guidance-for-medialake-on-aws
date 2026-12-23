"""Guardrail: every SigV4 call to the Media Lake API carries a caller proof.

The custom authorizer cannot check SigV4 on a CUSTOM method, so it binds a service
to its IAM role through ``X-ML-Caller-Proof`` (service-caller-proof design,
section 9). A signing site that skips the proof is counted as unproven and, once
the service requires proofs, refused. AST scan of ``backend/src`` and the
shared-utilities layer: a function that calls ``.add_auth(...)`` on a ``SigV4Auth``
must also call ``add_caller_proof`` or ``proof_headers``.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
ROOTS = ("backend/src", "layers/shared-utilities/python", "infra/custom_resources")
#: Extensions are versioned and released versions are immutable, so only the newest
#: version of each extension must send proofs (an older one is upgraded, not edited).
EXTENSION_KINDS = ("agents", "connectors", "nodes")
_VENDORED = {".venv", "venv", "node_modules", "site-packages", "__pycache__"}

#: Signing sites that are not calls to the Media Lake REST API.
_NOT_THE_API: dict[str, str] = {
    "layers/shared-utilities/python/shared_utilities/health_route.py": "signs for OpenSearch (es)",
    "layers/shared-utilities/python/shared_utilities/caller_proof.py": "presigns the proof itself",
    "extensions/connectors/gcs/1.0.0/src/gcs_auth.py": (
        "signs a GetCallerIdentity request that is Google's sign-in subject token (sent to "
        "Google's token service, never to the Media Lake API)"
    ),
}

_PROOF_CALLS = {"add_caller_proof", "proof_headers", "caller_proof_headers", "_proof_header"}


def _version_key(name: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in name.split("."))
    except ValueError:
        return ()


def _latest_extension_dirs() -> list[pathlib.Path]:
    out = []
    for kind in EXTENSION_KINDS:
        for ext in sorted((REPO_ROOT / "extensions" / kind).glob("*/")):
            versions = [d for d in ext.iterdir() if d.is_dir() and _version_key(d.name)]
            if versions:
                out.append(max(versions, key=lambda d: _version_key(d.name)))
    return out


def _files() -> list[pathlib.Path]:
    out = []
    roots = [REPO_ROOT / r for r in ROOTS] + _latest_extension_dirs()
    for root in roots:
        for p in root.rglob("*.py"):
            if _VENDORED & set(p.parts) or "tests" in p.parts or p.name.startswith("test_"):
                continue
            out.append(p)
    return out


def _calls(fn: ast.AST) -> set[str]:
    names = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            names.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return names


def _signs(fn: ast.AST) -> bool:
    return "SigV4Auth" in _calls(fn) and "add_auth" in _calls(fn)


@pytest.mark.parametrize("path", _files(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_signing_sites_send_a_caller_proof(path: pathlib.Path) -> None:
    rel = str(path.relative_to(REPO_ROOT))
    if rel in _NOT_THE_API:
        return
    src = path.read_text(encoding="utf-8")
    if "SigV4Auth" not in src:
        return
    tree = ast.parse(src, filename=rel)
    missing = [
        f"{fn.name} (line {fn.lineno})"
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        and _signs(fn)
        and not (_calls(fn) & _PROOF_CALLS)
    ]
    assert missing == [], (
        f"{rel}: SigV4-signs without a caller proof in {missing}. Call "
        "shared_utilities.caller_proof.add_caller_proof(request, credentials) before "
        "add_auth, or list the file in _NOT_THE_API with the service it signs for."
    )


def test_custom_resource_copies_of_caller_proof_match_shared_utilities() -> None:
    """Custom-resource Lambdas attach no layers, so each ships a copy of the module."""
    shared = (
        REPO_ROOT / "layers/shared-utilities/python/shared_utilities/caller_proof.py"
    ).read_text()
    copies = sorted((REPO_ROOT / "infra/custom_resources").rglob("caller_proof.py"))
    assert copies, "expected the custom resources that call the API to ship caller_proof.py"
    stale = [str(c.relative_to(REPO_ROOT)) for c in copies if c.read_text() != shared]
    assert stale == [], f"copy shared_utilities/caller_proof.py over: {stale}"
