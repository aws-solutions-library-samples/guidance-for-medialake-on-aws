"""Hash computation utilities for Lambda Layers.

This module provides functions to compute hashes of layer definitions
for change detection in the build pipeline.
"""

import hashlib
from collections.abc import Sequence
from pathlib import Path


def compute_layer_hash(layer_path: str | Path, lock_file_path: str | Path) -> str:
    """Compute SHA-256 hash of layer definition.

    Combines the content of the layer's pyproject.toml and the workspace
    uv.lock file to create a deterministic hash. If either file changes,
    the hash will change, triggering a rebuild.

    Args:
        layer_path: Path to layer directory containing pyproject.toml
        lock_file_path: Path to workspace uv.lock file

    Returns:
        First 12 characters of SHA-256 hash

    Raises:
        FileNotFoundError: If pyproject.toml or uv.lock doesn't exist

    **Hash Computation Determinism**
    """
    layer_path = Path(layer_path)
    lock_file_path = Path(lock_file_path)

    h = hashlib.sha256()

    # Hash pyproject.toml for this layer
    pyproject_path = layer_path / "pyproject.toml"
    if not pyproject_path.exists():
        raise FileNotFoundError(f"pyproject.toml not found in {layer_path}")

    with open(pyproject_path, "rb") as f:
        h.update(f.read())

    # Hash uv.lock (workspace-wide)
    if not lock_file_path.exists():
        raise FileNotFoundError(f"uv.lock not found at {lock_file_path}")

    with open(lock_file_path, "rb") as f:
        h.update(f.read())

    return h.hexdigest()[:12]


def compute_domain_layer_hash(
    layer_path: str | Path,
    domain_source_path: str | Path,
    lock_file_path: str | Path,
) -> str:
    """Compute SHA-256 hash of a domain layer definition.

    Combines the content of the layer's pyproject.toml, the workspace
    uv.lock file, and all .py files from domain/ and infra/ subdirectories
    of the domain source path. If any input changes, the hash will change,
    triggering a rebuild.

    Args:
        layer_path: Path to layer directory containing pyproject.toml
        domain_source_path: Path to domain source directory (e.g. backend/src/assets)
        lock_file_path: Path to workspace uv.lock file

    Returns:
        First 12 characters of SHA-256 hex digest

    Raises:
        FileNotFoundError: If pyproject.toml or uv.lock doesn't exist

    **Hash Computation Determinism**
    """
    layer_path = Path(layer_path)
    domain_source_path = Path(domain_source_path)
    lock_file_path = Path(lock_file_path)

    h = hashlib.sha256()

    # Hash pyproject.toml
    pyproject_path = layer_path / "pyproject.toml"
    if not pyproject_path.exists():
        raise FileNotFoundError(f"pyproject.toml not found in {layer_path}")
    h.update(pyproject_path.read_bytes())

    # Hash uv.lock
    if not lock_file_path.exists():
        raise FileNotFoundError(f"uv.lock not found at {lock_file_path}")
    h.update(lock_file_path.read_bytes())

    # Hash source files in domain/, infra/, and stubs/ (sorted for determinism)
    for subdir in ["domain", "infra", "stubs"]:
        src_dir = domain_source_path / subdir
        if src_dir.exists():
            for py_file in sorted(src_dir.rglob("*.py")):
                rel = py_file.relative_to(src_dir)
                h.update(f"{subdir}/{rel}".encode())
                h.update(py_file.read_bytes())

    return h.hexdigest()[:12]


def is_domain_layer(layer_name: str) -> bool:
    """Check if a layer name is a domain layer (starts with 'domain-').

    Args:
        layer_name: The layer name to check

    Returns:
        True if the layer name starts with 'domain-', False otherwise

    **Domain Layer Name Classification**
    """
    return layer_name.startswith("domain-")


def domain_name_from_layer(layer_name: str) -> str:
    """Extract domain name from a domain layer name.

    Args:
        layer_name: The layer name (e.g. 'domain-assets')

    Returns:
        The domain name (e.g. 'assets')

    Raises:
        ValueError: If the layer name does not start with 'domain-'

    **Domain Layer Name Round-Trip**
    """
    if not is_domain_layer(layer_name):
        raise ValueError(f"Not a domain layer: {layer_name}")
    return layer_name[len("domain-") :]


def should_rebuild_layer(computed_hash: str, stored_hash: str | None) -> bool:
    """Determine if a layer should be rebuilt based on hash comparison.

    Args:
        computed_hash: The newly computed hash of the layer
        stored_hash: The previously stored hash (None if no previous build)

    Returns:
        True if the layer should be rebuilt, False otherwise

    **Hash Comparison Determines Rebuild**
    """
    if stored_hash is None:
        return True
    return computed_hash != stored_hash


def compute_all_layer_hashes(
    workspace_root: str | Path,
    layer_names: list[str],
) -> dict[str, str]:
    """Compute hashes for all layers in a workspace.

    Dispatches domain layers (starting with 'domain-') to
    compute_domain_layer_hash() and shared layers to compute_layer_hash().

    Args:
        workspace_root: Path to the workspace root directory
        layer_names: List of layer directory names to hash

    Returns:
        Dictionary mapping layer names to their computed hashes

    Raises:
        FileNotFoundError: If any required file is missing

    **Hash Dispatch Correctness**
    """
    workspace_root = Path(workspace_root)
    lock_file_path = workspace_root / "uv.lock"

    hashes = {}
    for layer_name in layer_names:
        layer_path = workspace_root / layer_name

        if is_domain_layer(layer_name):
            domain_name = domain_name_from_layer(layer_name)
            domain_source_path = workspace_root / "backend" / "src" / domain_name
            hashes[layer_name] = compute_domain_layer_hash(
                layer_path, domain_source_path, lock_file_path
            )
        else:
            hashes[layer_name] = compute_layer_hash(layer_path, lock_file_path)

    return hashes


def compute_pipeline_node_hash(
    node_src_path: str | Path,
    extra_paths: Sequence[str | Path] = (),
) -> str:
    """Compute SHA-256 of every file under a pipeline node's src/ directory.

    Files are sorted by path for deterministic hashing across platforms.
    Paths are normalised with forward slashes so macOS and Linux agree.
    Returns the first 12 hex characters (matches the existing
    ``compute_layer_hash`` convention).

    Args:
        node_src_path: Path to a ``extensions/nodes/{id}/{version}/src/``
            directory (or any directory containing the handler source files).
        extra_paths: Additional directories (or single files) whose contents are baked into
            the built artifact and must therefore invalidate the hash when
            they change. Container-packaged nodes COPY shared sources (e.g.
            ``layers/node-middleware-python/python/node_middleware``) into
            the image, so a middleware change must force an image rebuild
            even when the node's own ``src/`` is untouched. When empty the
            hash is byte-identical to the historical single-path form (so
            zip nodes, which get the middleware via a Lambda layer, keep
            their stored hashes).

    Returns:
        First 12 hexadecimal characters of the SHA-256 digest.

    Raises:
        FileNotFoundError: If ``node_src_path`` or any extra path does not
            exist.

    Rebuilds skip when source is unchanged.
    """
    node_src_path = Path(node_src_path)
    if not node_src_path.exists():
        raise FileNotFoundError(f"Pipeline node src directory not found: {node_src_path}")

    h = hashlib.sha256()

    def _hash_tree(root: Path, namespace: str = "") -> None:
        # A single file is hashed as itself: the trigger artifact bakes in two
        # individual domain modules, and silently hashing a file to nothing would
        # leave an edit to either unable to trigger a rebuild.
        if root.is_file():
            h.update(f"{namespace}{root.name}".encode())
            h.update(b"\0")
            h.update(root.read_bytes())
            return
        # sorted(rglob) gives a deterministic order regardless of filesystem
        for entry in sorted(root.rglob("*")):
            if not entry.is_file():
                continue
            # Normalise the relative path to POSIX so macOS and Linux hash alike
            rel = entry.relative_to(root).as_posix()
            h.update(f"{namespace}{rel}".encode())
            h.update(b"\0")
            h.update(entry.read_bytes())

    _hash_tree(node_src_path)
    for idx, extra in enumerate(extra_paths):
        extra_path = Path(extra)
        if not extra_path.exists():
            raise FileNotFoundError(f"Pipeline node extra hash path not found: {extra_path}")
        # Namespace extra trees so their relative paths can never collide
        # with (or reorder against) the node's own src/ entries.
        _hash_tree(extra_path, namespace=f"__extra__{idx}/{extra_path.name}/")

    return h.hexdigest()[:12]
