"""Node runtime registry — single source of truth for multi-language nodes.

This module maps each Lambda runtime a pipeline node may declare to the facts
the build and provisioning paths need: how to build it, its default handler,
which CPU architectures it supports, whether it is a managed Lambda runtime or
an OS-only ``provided.*`` custom runtime, and whether it links the node
middleware.

It is deliberately **dependency-free pure Python** so it can be imported from:

* the pipeline **provisioner** (``backend/src/pipelines/infra/provisioner.py``)
  to derive ``Handler`` and ``Architectures`` instead of hardcoding them, and
* **build tooling / tests** that validate the derived build set and the
  per-version ``node-manifest.json`` entries it comes from.

Adding a language is a data change here plus a build branch in
``layers/build_config/buildspec-pipeline-nodes.yml`` (zip) — never an edit to a
growing ``case`` with a hard error.

"""

from __future__ import annotations

from dataclasses import dataclass, field

# Canonical CPU architectures. These are the two Lambda supports and the two
# the manifest ``architecture`` field accepts. ``arm64`` is the default
# everywhere (every pre-existing node is arm64).
ARCH_ARM64 = "arm64"
ARCH_X86_64 = "x86_64"
SUPPORTED_ARCHITECTURES = (ARCH_ARM64, ARCH_X86_64)
DEFAULT_ARCHITECTURE = ARCH_ARM64

# Build strategies the zip buildspec knows how to run. The provisioner does not
# care about these; the buildspec dispatches on them.
BUILD_PYTHON = "python"
BUILD_NODE = "node"
BUILD_RUST = "rust"
BUILD_GO = "go"
BUILD_JAVA = "java"
BUILD_RUBY = "ruby"
BUILD_DOTNET = "dotnet"
BUILD_CPP = "cpp"


@dataclass(frozen=True)
class RuntimeSpec:
    """Everything the build + provisioning paths need about one runtime.

    Attributes:
        build_strategy: Which build branch the zip buildspec runs.
        default_handler: The ``Handler`` the provisioner sends when a node
            does not override it. For ``provided.*`` custom runtimes this is
            ``"bootstrap"`` (the binary name); for managed runtimes it is the
            language's conventional handler shape.
        managed: ``True`` for a managed Lambda runtime (Lambda supplies the
            runtime), ``False`` for OS-only ``provided.*`` custom runtimes
            (the artifact ships its own ``bootstrap``).
        supported_architectures: Architectures this runtime can be built and
            provisioned for.
        needs_middleware: Whether nodes on this runtime link a language port of
            the node middleware. Every first-class node runtime does; kept as a
            field so a future non-node runtime can opt out without code changes.
        aliases: Extra runtime identifiers that resolve to this same spec
            (e.g. older ``pythonX.Y`` / ``nodejsXX.x`` pins). Exact ids win;
            aliases are matched by prefix family in :func:`resolve`.
    """

    build_strategy: str
    default_handler: str
    managed: bool
    supported_architectures: tuple[str, ...] = SUPPORTED_ARCHITECTURES
    needs_middleware: bool = True
    aliases: tuple[str, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# The registry. Keys are the exact runtime identifiers a manifest may declare.
# ---------------------------------------------------------------------------
_REGISTRY: dict[str, RuntimeSpec] = {
    # --- Existing, already-supported runtimes -----------------------------
    "python3.13": RuntimeSpec(
        build_strategy=BUILD_PYTHON,
        default_handler="handler.handler",
        managed=True,
    ),
    "nodejs24.x": RuntimeSpec(
        build_strategy=BUILD_NODE,
        default_handler="handler.handler",
        managed=True,
    ),
    # --- Custom (OS-only) runtimes: one ``bootstrap`` per architecture ----
    # Rust and Go both compile to a native ``bootstrap`` on provided.al2023.
    # They share one runtime id; the manifest's ``runtime`` is provided.al2023
    # for both, so the build_strategy cannot be inferred from the runtime id
    # alone — the manifest carries an explicit ``build`` hint resolved by
    # :func:`resolve_build_strategy`. The default spec here is Rust (priority
    # #1); Go overrides ``build`` in its manifest entries.
    "provided.al2023": RuntimeSpec(
        build_strategy=BUILD_RUST,
        default_handler="bootstrap",
        managed=False,
    ),
    "provided.al2": RuntimeSpec(
        build_strategy=BUILD_RUST,
        default_handler="bootstrap",
        managed=False,
    ),
    # --- Managed runtimes for the remaining languages ---------------------
    "java21": RuntimeSpec(
        build_strategy=BUILD_JAVA,
        # Java Lambda handler is `package.Class::method`. The reference node
        # uses `com.medialake.node.<node>.Handler::handleRequest`; a real node
        # overrides this via the manifest `handler` field. NOTE: the Java Lambda
        # runtime reports the error class's FULLY-QUALIFIED name as errorType
        # (e.g. com.medialake.node.middleware.NodeContractError), so the ASL
        # generator must match the FQN for Java nodes — unlike Python/Rust which
        # surface the bare taxonomy name. Verified live in UAT2.
        default_handler="com.medialake.node.Handler::handleRequest",
        managed=True,
    ),
    "ruby3.3": RuntimeSpec(
        build_strategy=BUILD_RUBY,
        default_handler="handler.handler",
        managed=True,
    ),
    "dotnet8": RuntimeSpec(
        build_strategy=BUILD_DOTNET,
        default_handler="MediaLake.Node::MediaLake.Node.Handler::HandleAsync",
        managed=True,
    ),
}

# Runtime-id prefixes -> canonical registry key, so version pins like
# ``python3.12`` / ``nodejs22.x`` / ``java17`` resolve without an entry each.
_FAMILY_PREFIXES: tuple[tuple[str, str], ...] = (
    ("python", "python3.13"),
    ("nodejs", "nodejs24.x"),
    ("java", "java21"),
    ("ruby", "ruby3.3"),
    ("dotnet", "dotnet8"),
    ("provided", "provided.al2023"),
)

# Explicit ``build`` hint values a manifest may set (needed to disambiguate the
# shared ``provided.*`` runtime between Rust and Go, and available to force a
# strategy for any runtime). Maps to a build_strategy constant.
_BUILD_HINTS: dict[str, str] = {
    "rust": BUILD_RUST,
    "go": BUILD_GO,
    "cpp": BUILD_CPP,
    "python": BUILD_PYTHON,
    "node": BUILD_NODE,
    "nodejs": BUILD_NODE,
    "java": BUILD_JAVA,
    "ruby": BUILD_RUBY,
    "dotnet": BUILD_DOTNET,
}


class UnsupportedRuntimeError(ValueError):
    """Raised when a manifest declares a runtime the registry does not know."""


def resolve(runtime: str) -> RuntimeSpec:
    """Return the :class:`RuntimeSpec` for ``runtime``.

    Matches an exact registry key first, then falls back to the runtime family
    prefix (so ``python3.12`` resolves to the ``python`` spec). Raises
    :class:`UnsupportedRuntimeError` for anything unknown — a manifest cannot
    declare a runtime the build/provisioning paths do not understand.
    """
    if not runtime:
        raise UnsupportedRuntimeError("empty runtime")
    spec = _REGISTRY.get(runtime)
    if spec is not None:
        return spec
    for prefix, key in _FAMILY_PREFIXES:
        if runtime.startswith(prefix):
            return _REGISTRY[key]
    raise UnsupportedRuntimeError(
        f"unsupported runtime {runtime!r}; known: {sorted(_REGISTRY)} "
        f"or families {[p for p, _ in _FAMILY_PREFIXES]}"
    )


def is_supported(runtime: str) -> bool:
    """Whether ``runtime`` resolves to a known spec."""
    try:
        resolve(runtime)
    except UnsupportedRuntimeError:
        return False
    return True


def resolve_build_strategy(runtime: str, build_hint: str | None = None) -> str:
    """Return the build strategy for a node.

    ``build_hint`` (the manifest's optional ``build`` field) wins when present
    — this is what disambiguates the shared ``provided.al2023`` runtime between
    Rust and Go. Otherwise the runtime's default strategy is used.
    """
    if build_hint:
        hinted = _BUILD_HINTS.get(build_hint.lower())
        if hinted is None:
            raise UnsupportedRuntimeError(
                f"unknown build hint {build_hint!r}; known: {sorted(_BUILD_HINTS)}"
            )
        return hinted
    return resolve(runtime).build_strategy


def default_handler(runtime: str) -> str:
    """The default Lambda ``Handler`` for ``runtime`` (custom runtimes: ``bootstrap``)."""
    return resolve(runtime).default_handler


def normalize_architecture(architecture: str | None) -> str:
    """Validate/normalize a manifest ``architecture`` value.

    ``None``/empty -> the default (``arm64``). Any value outside
    :data:`SUPPORTED_ARCHITECTURES` raises :class:`ValueError` so a bad value is
    caught at authoring/validation time, not at ``CreateFunction`` mid-deploy.
    """
    if not architecture:
        return DEFAULT_ARCHITECTURE
    arch = architecture.strip().lower()
    # Accept common synonyms.
    if arch in ("aarch64",):
        arch = ARCH_ARM64
    if arch in ("amd64", "x64", "x86-64"):
        arch = ARCH_X86_64
    if arch not in SUPPORTED_ARCHITECTURES:
        raise ValueError(
            f"unsupported architecture {architecture!r}; supported: {list(SUPPORTED_ARCHITECTURES)}"
        )
    return arch


def supports_architecture(runtime: str, architecture: str) -> bool:
    """Whether ``runtime`` can be built/provisioned for ``architecture``."""
    arch = normalize_architecture(architecture)
    return arch in resolve(runtime).supported_architectures


def known_runtimes() -> tuple[str, ...]:
    """All exact runtime keys the registry knows (sorted)."""
    return tuple(sorted(_REGISTRY))
