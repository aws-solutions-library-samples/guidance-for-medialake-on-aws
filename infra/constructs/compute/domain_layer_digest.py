"""What a domain layer was built from, so a service stack can refuse a stale one.

A service Lambda's handler code ships with its own stack, while the ``domain/`` and
``infra/`` packages it imports ship in its domain layer, which ``LayerBuildStack``
builds. A stack deployed on its own after a domain change took the layer ARN SSM
still held, so new handlers ran against old domain code and failed at import (seen in
<dev-account>).

:func:`domain_layer_source_digest` hashes exactly what ``build-domain-layer.yml``
packages for one domain. ``LayerBuildStack`` passes it to the layer build, which
writes it to SSM next to the layer ARN once the layer is published.
``PythonLambdaConstruct.lookup_domain_layer`` computes it again in the consuming
stack and adds a CloudFormation Rule comparing the two, so CloudFormation rejects the
deploy before changing anything when they differ.
"""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path

from repo_paths import REPO_ROOT

#: The packages ``build-domain-layer.yml`` copies from ``backend/src/{domain}/``.
_PACKAGED_DIRS = ("domain", "infra", "stubs")

#: What decides the layer's third-party dependencies (``uv export --package``).
_DEPENDENCY_FILES = ("layers/pyproject.toml", "layers/uv.lock")

#: Context key that skips the freshness Rule (``-c allowStaleDomainLayers=true``).
ALLOW_STALE_CONTEXT_KEY = "allowStaleDomainLayers"


def _packaged_files(root: Path, domain_name: str) -> list[Path]:
    files: list[Path] = []
    for name in _PACKAGED_DIRS:
        base = root / "backend" / "src" / domain_name / name
        if base.is_dir():
            files += [
                p
                for p in base.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts and p.suffix not in {".pyc", ".pyo"}
            ]
    for rel in (*_DEPENDENCY_FILES, f"layers/domain-{domain_name}/pyproject.toml"):
        path = root / rel
        if path.is_file():
            files.append(path)
    return sorted(files)


@functools.cache
def domain_layer_source_digest(domain_name: str, root: Path = REPO_ROOT) -> str:
    """``sha256:<hex>`` over the paths and bytes of what the domain's layer packages."""
    digest = hashlib.sha256()
    for path in _packaged_files(root, domain_name):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"
