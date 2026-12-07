"""What a Node.js Lambda artifact was built from, so a service stack can refuse a stale one.

Node.js Lambdas (the models service) do not ship their code with their own stack.
``NodeBuildStack`` builds every function in CodeBuild and writes the artifact's S3 key
to SSM; ``ModelsServiceStack`` reads that key. Deploying the service stack without
``NodeBuildStack`` therefore succeeds and runs whatever was last built.

On a test deployment that was code from before service callers had to prove their IAM role: the
models service's calls to the Prompt Service were refused ("Service call sent no
caller proof"), so every pipeline step that invokes a model with a prompt failed with
"Model invocation failed", while the service stack had been deployed a day after the
fix.

:func:`node_service_source_digest` hashes the sources a service's bundle is built
from. ``NodeBuildStack`` writes it into the build manifest; the build writes it to SSM
next to the artifact key once the function is built. ``ModelsService`` computes it
again and adds a CloudFormation Rule comparing the two, so a stale artifact fails the
deploy at changeset validation, the same way ``_require_current_domain_layer`` does for
Python domain layers.
"""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path

from repo_paths import REPO_ROOT

#: Context key that skips the freshness Rule (``-c allowStaleNodeArtifacts=true``).
ALLOW_STALE_NODE_CONTEXT_KEY = "allowStaleNodeArtifacts"

#: Directories never part of a bundle's inputs (mirrors the NodeBuildStack asset excludes).
_EXCLUDED_PARTS = frozenset({"node_modules", "dist", ".turbo", "__pycache__", ".pytest_cache"})

#: Shared sources every Node.js service bundle can import.
_SHARED = ("backend/src/shared-node/utilities", "backend/src/shared-node/tsconfig.base.json")


def _files(root: Path, rel: str) -> list[Path]:
    base = root / rel
    if base.is_file():
        return [base]
    if not base.is_dir():
        return []
    return [
        p
        for p in base.rglob("*")
        if p.is_file() and not (_EXCLUDED_PARTS & set(p.relative_to(base).parts))
    ]


@functools.cache
def node_service_source_digest(source_path: str, root: Path = REPO_ROOT) -> str:
    """``sha256:<hex>`` over the paths and bytes a service's Node.js bundle is built from.

    ``source_path`` is the service directory as the build definition names it
    (``backend/src/models``).
    """
    digest = hashlib.sha256()
    files = sorted({p for rel in (source_path, *_SHARED) for p in _files(root, rel)})
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


__all__ = ["ALLOW_STALE_NODE_CONTEXT_KEY", "node_service_source_digest"]
