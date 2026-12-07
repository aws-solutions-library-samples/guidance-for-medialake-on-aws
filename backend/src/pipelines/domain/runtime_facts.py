"""Runtime facts for node provisioning — Lambda-path-safe twin of the registry.

The authoritative runtime registry lives at
``layers/build_config/node_runtimes.py`` and is used by the build tooling and
tests. That path is NOT on the pipelines Lambda's import path, so this module
carries the small subset the **provisioner** needs at deploy time: the default
Lambda ``Handler`` and the CPU ``Architectures`` for a given runtime string.

The two must stay in agreement; a parity test
(``backend/tests/pipelines/test_runtime_facts_parity.py``) asserts that every
runtime known here resolves to the same handler/architecture facts in the
registry, so a divergence fails CI rather than a deploy.

Pure Python — no AWS imports.

"""

from __future__ import annotations

ARCH_ARM64 = "arm64"
ARCH_X86_64 = "x86_64"
_SUPPORTED_ARCHITECTURES = (ARCH_ARM64, ARCH_X86_64)
DEFAULT_ARCHITECTURE = ARCH_ARM64

# Exact runtime id -> default Lambda Handler. Custom (OS-only) runtimes ship a
# ``bootstrap`` binary, so their handler is the binary name.
_DEFAULT_HANDLERS: dict[str, str] = {
    "python3.13": "handler.handler",
    "nodejs24.x": "handler.handler",
    "provided.al2023": "bootstrap",
    "provided.al2": "bootstrap",
    "java21": "com.medialake.node.Handler::handleRequest",
    "ruby3.3": "handler.handler",
    "dotnet8": "MediaLake.Node::MediaLake.Node.Handler::HandleAsync",
}

# Runtime family prefix -> default handler, so version pins resolve without an
# entry each (e.g. ``python3.12`` -> ``handler.handler``).
_FAMILY_HANDLERS: tuple[tuple[str, str], ...] = (
    ("python", "handler.handler"),
    ("nodejs", "handler.handler"),
    ("provided", "bootstrap"),
    ("java", "com.medialake.node.Handler::handleRequest"),
    ("ruby", "handler.handler"),
    ("dotnet", "MediaLake.Node::MediaLake.Node.Handler::HandleAsync"),
)

# The legacy default preserved for every pre-existing zip node.
_LEGACY_DEFAULT_HANDLER = "handler.handler"


def default_handler(runtime: str) -> str:
    """Return the default Lambda ``Handler`` for ``runtime``.

    Exact match first, then runtime family prefix. Unknown runtimes fall back
    to the legacy ``handler.handler`` so the change is backward-compatible for
    any runtime string not yet catalogued (the manifest can always override).
    """
    if not runtime:
        return _LEGACY_DEFAULT_HANDLER
    exact = _DEFAULT_HANDLERS.get(runtime)
    if exact is not None:
        return exact
    for prefix, handler in _FAMILY_HANDLERS:
        if runtime.startswith(prefix):
            return handler
    return _LEGACY_DEFAULT_HANDLER


def normalize_architecture(architecture: str | None) -> str:
    """Validate/normalize an ``architecture`` value; default ``arm64``.

    Raises ``ValueError`` for anything outside ``{arm64, x86_64}`` so a bad
    value fails before ``CreateFunction`` rather than mid-deploy.
    """
    if not architecture:
        return DEFAULT_ARCHITECTURE
    arch = architecture.strip().lower()
    if arch == "aarch64":
        arch = ARCH_ARM64
    if arch in ("amd64", "x64", "x86-64"):
        arch = ARCH_X86_64
    if arch not in _SUPPORTED_ARCHITECTURES:
        raise ValueError(
            f"unsupported architecture {architecture!r}; "
            f"supported: {list(_SUPPORTED_ARCHITECTURES)}"
        )
    return arch


def lambda_architectures(architecture: str | None) -> list[str]:
    """Return the Lambda ``Architectures`` list for a manifest architecture."""
    return [normalize_architecture(architecture)]
