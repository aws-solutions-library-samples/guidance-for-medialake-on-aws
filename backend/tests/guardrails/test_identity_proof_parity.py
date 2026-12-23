"""Every vendored copy of the identity-proof minter is byte-identical to the shared one.

A service call proves its caller with a presigned ``sts:GetCallerIdentity``
(``layers/shared-utilities/python/shared_utilities/identity_proof.py``). Code that cannot import the shared-utilities layer — the node
middleware, the CDK custom resources, the AgentCore runtimes (interface agent, LangGraph
specialist) — carries a COPY. A copy that drifts (another signed header, another lifetime,
another audience rule) mints proofs the authorizer rejects, and the failure shows up as
401s from one caller in one environment.

The authorizer's own ``backend/src/auth/custom_authorizer/identity_proof.py`` is the
VERIFIER, a different module, and is excluded by path.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CANONICAL = REPO / "layers/shared-utilities/python/shared_utilities/identity_proof.py"
VERIFIER = REPO / "backend/src/auth/custom_authorizer/identity_proof.py"

#: Copies that must exist. Discovery below also catches any copy added later.
REQUIRED_COPIES = (
    "layers/node-middleware-python/python/medialake_node_core/identity_proof.py",
    "infra/custom_resources/instantiate_default_pipelines/identity_proof.py",
    "infra/custom_resources/seed_face_indexes/identity_proof.py",
    # Both AgentCore runtimes post a run's C2 context and events as
    # agents-run-contract: the interface agent and the LangGraph specialist.
    "extensions/agents/interface-agent/1.0.0/src/identity_proof.py",
    "extensions/agents/interface-agent/1.1.0/src/identity_proof.py",
    "extensions/agents/langgraph-specialist/1.0.0/src/identity_proof.py",
    # The S3 connector: satellite Workers run without the platform layers.
    "extensions/connectors/s3/1.0.0/src/identity_proof.py",
    # The TAMS connector's worker signs its platform calls as connector-worker.
    "extensions/connectors/tams/1.0.0/src/identity_proof.py",
    "extensions/connectors/tams/1.1.0/src/identity_proof.py",
)

_SKIP_PARTS = {"node_modules", ".venv", "cdk.out", "build", "dist", "__pycache__", ".git"}


def _discovered() -> list[Path]:
    """Every ``identity_proof.py`` outside dependency/build trees (pruned while walking)."""
    found = []
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in _SKIP_PARTS]
        if "identity_proof.py" not in files:
            continue
        path = Path(root) / "identity_proof.py"
        if path not in (CANONICAL, VERIFIER):
            found.append(path)
    return sorted(found)


def test_the_required_copies_exist():
    missing = [rel for rel in REQUIRED_COPIES if not (REPO / rel).is_file()]
    assert not missing, missing


def test_every_copy_is_byte_identical_to_the_shared_module():
    canonical = CANONICAL.read_bytes()
    drifted = [
        str(path.relative_to(REPO)) for path in _discovered() if path.read_bytes() != canonical
    ]
    assert not drifted, (
        "identity_proof.py copies drifted from layers/shared-utilities/python/"
        f"shared_utilities/identity_proof.py — re-copy the shared module: {drifted}"
    )


def test_discovery_finds_at_least_the_required_copies():
    discovered = {str(path.relative_to(REPO)) for path in _discovered()}
    assert set(REQUIRED_COPIES) <= discovered


#: The TypeScript minter and its copy. Pinned to the Python minter by a shared
#: known-answer proof (``identity_proof.test.mjs`` / ``test_identity_proof.py``).
TS_CANONICAL = REPO / "layers/node-middleware-js/nodejs/node_middleware/identity_proof.ts"
TS_COPIES = ("backend/src/models/infra/identity-proof.ts",)


def test_the_typescript_copies_are_byte_identical():
    canonical = TS_CANONICAL.read_bytes()
    drifted = [rel for rel in TS_COPIES if (REPO / rel).read_bytes() != canonical]
    assert not drifted, (
        "identity-proof TypeScript copies drifted from "
        f"layers/node-middleware-js/nodejs/node_middleware/identity_proof.ts: {drifted}"
    )
