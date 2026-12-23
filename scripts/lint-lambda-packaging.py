#!/usr/bin/env python3
"""
Lint script: Detect Lambda packaging regressions for migrated domains.

Scans CDK constructs and stacks for:
1. entry= patterns pointing to domain root (e.g., entry="backend/src/{domain}")
   without a handler subdirectory — migrated domains must use handler-only entry paths.
2. Missing domain/** and infra/** in exclude patterns for migrated domain Lambdas
   that use LambdaFactory methods (entry= keyword).

The 14 migrated domains:
  assets, nodes, indexes, audit, pipelines, permissions, teams, users,
  tenants, config, integrations, connectors, me, notifications

Notifications is excluded from entry-path checks because it uses raw
lambda_.Function constructs with handlers at the domain root level.

Exit codes:
  0 — no violations found
  1 — one or more violations found

"""

import json
import ast
import re
import sys
from pathlib import Path

MIGRATED_DOMAINS = [
    "assets",
    "nodes",
    "indexes",
    "audit",
    "pipelines",
    "permissions",
    "teams",
    "users",
    "tenants",
    "config",
    "integrations",
    "connectors",
    "me",
]

# Notifications is deferred — only has domain/events.py, minimal benefit.
# Re-add after building the layer: bash layers/scripts/build-all.sh dev --parallel --wait

# Domains that have both domain/ and infra/ directories
DOMAINS_WITH_INFRA = {
    "assets",
    "nodes",
    "indexes",
    "audit",
    "pipelines",
    "permissions",
    "teams",
    "users",
    "tenants",
    "config",
    "integrations",
    "connectors",
}

SCAN_DIRS = [
    Path("infra/constructs"),
    Path("infra/stacks"),
]

# ---------------------------------------------------------------------------
# Node-attachable layers
# ---------------------------------------------------------------------------
# Import names each node-attachable layer provides. Mirrors
# ``LambdaLayers.NODE_ATTACHABLE_LAYER_PROVIDES`` in ``infra/constants/_layers.py``
# — this script runs standalone in pre-commit and CI with no CDK import path, so
# it cannot read that constant. An infra test asserts the two agree.
#
# WHY THIS CHECK EXISTS. A node bundling a dependency an allowlisted layer already
# provides is not merely wasteful: node artifacts are capped, the bundled copy
# shadows or is shadowed by the layer copy depending on sys.path order, and the
# two versions drift independently. Naming the layer costs one manifest line and
# gets a version the platform builds and patches centrally.
NODE_ATTACHABLE_LAYER_PROVIDES: dict[str, tuple[str, ...]] = {
    "imaging-python": ("pyvips", "numpy"),
    "ffmpeg-python": ("imageio_ffmpeg",),
}

#: PyPI distribution names → the import name a layer advertises. A node's
#: pyproject/requirements names the DISTRIBUTION (``pyvips[binary]``), while the
#: layer manifest above lists what a node would ``import``.
_DISTRIBUTION_TO_IMPORT: dict[str, str] = {
    "pyvips": "pyvips",
    "pyvips-binary": "pyvips",
    "numpy": "numpy",
    "imageio-ffmpeg": "imageio_ffmpeg",
    "imageio_ffmpeg": "imageio_ffmpeg",
}

#: Where node sources live. Only zip-packaged nodes are checked — a container node
#: cannot attach layers at all, so bundling is the *correct* answer there
#: and flagging it would be advice a node author must ignore.
_NODE_ROOT = Path("extensions/nodes")

_REQUIREMENT_LINE = re.compile(r"^\s*[\"']?([A-Za-z0-9][A-Za-z0-9._-]*)")


def _is_in_docstring(lines: list[str], line_idx: int) -> bool:
    """Heuristic: check if a line is inside a triple-quoted docstring."""
    triple_count = 0
    for i in range(line_idx):
        line = lines[i]
        # Count triple-quote toggles (both ''' and """)
        triple_count += line.count('"""') + line.count("'''")
    # If odd number of triple-quote markers before this line, we're inside a docstring
    return triple_count % 2 == 1


def _file_has_exclude_patterns(
    content: str, need_domain: bool, need_infra: bool
) -> bool:
    """Check if the file defines domain/**/infra/** excludes anywhere (e.g., in a variable)."""
    has_domain = not need_domain or bool(re.search(r"""["']domain/\*\*["']""", content))
    has_infra = not need_infra or bool(re.search(r"""["']infra/\*\*["']""", content))
    return has_domain and has_infra


def find_python_files() -> list[Path]:
    """Discover all Python files in CDK construct and stack directories."""
    files = []
    for scan_dir in SCAN_DIRS:
        if scan_dir.exists():
            files.extend(sorted(scan_dir.rglob("*.py")))
    return files


def check_domain_root_entries(filepath: Path, lines: list[str]) -> list[str]:
    """Check for entry= patterns pointing to domain root without handler subdir.

    Detects patterns like:
      entry="backend/src/assets"     (violation — domain root)
    But NOT:
      entry="backend/src/assets/api" (OK — handler subdirectory)
    """
    violations = []

    # Build regex for entry= domain root detection
    domains_pattern = "|".join(re.escape(d) for d in MIGRATED_DOMAINS)
    entry_root_re = re.compile(
        rf"""entry\s*=\s*["']backend/src/({domains_pattern})["']"""
    )
    code_from_asset_root_re = re.compile(
        rf"""Code\.from_asset\(\s*["']backend/src/({domains_pattern})["']"""
    )

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if _is_in_docstring(lines, i):
            continue

        for regex in (entry_root_re, code_from_asset_root_re):
            match = regex.search(line)
            if match:
                domain = match.group(1)
                violations.append(
                    f"{filepath}:{i + 1}: Domain-root entry path for migrated domain "
                    f"'{domain}': {stripped}"
                )

    return violations


def check_exclude_patterns(filepath: Path, content: str, lines: list[str]) -> list[str]:
    """Check that migrated domain Lambdas include domain/**/infra/** in excludes.

    Only checks entry= patterns from LambdaFactory calls (not raw Code.from_asset).
    Looks for exclude patterns both in the surrounding function call and in
    file-level variable definitions (e.g., COMMON_EXCLUDE).
    """
    violations = []

    domains_pattern = "|".join(re.escape(d) for d in MIGRATED_DOMAINS)
    entry_re = re.compile(
        rf"""entry\s*=\s*["']backend/src/({domains_pattern})(?:/[^"']+)?["']"""
    )

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if _is_in_docstring(lines, i):
            continue

        match = entry_re.search(line)
        if not match:
            continue

        domain = match.group(1)
        need_domain = True
        need_infra = domain in DOMAINS_WITH_INFRA

        # Check if the file globally defines the needed exclude patterns
        # (e.g., COMMON_EXCLUDE = [..., "domain/**", "infra/**"])
        if _file_has_exclude_patterns(content, need_domain, need_infra):
            continue

        missing = []
        if need_domain:
            missing.append("domain/**")
        if need_infra:
            missing.append("infra/**")

        if missing:
            violations.append(
                f"{filepath}:{i + 1}: Missing exclude pattern(s) {missing} "
                f"for migrated domain '{domain}': {stripped}"
            )

    return violations


def _declared_layers(manifest_path: Path) -> set[str]:
    """Layer names a node's ``node-manifest.json`` declares."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    declared = manifest.get("layers")
    return {str(name) for name in declared} if isinstance(declared, list) else set()


def _bundled_distributions(node_dir: Path) -> dict[str, Path]:
    """Distributions a node bundles, mapped to the file that declares them.

    Reads ``requirements.txt`` and ``pyproject.toml`` dependency lines. A regex
    rather than a TOML parse because this script is stdlib-only in pre-commit and
    the shapes it needs to recognise are one-per-line requirement strings in both
    formats.
    """
    found: dict[str, Path] = {}
    for candidate in ("requirements.txt", "pyproject.toml"):
        path = node_dir / candidate
        if not path.is_file():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            match = _REQUIREMENT_LINE.match(line)
            if not match:
                continue
            name = match.group(1).lower()
            if name in _DISTRIBUTION_TO_IMPORT:
                found.setdefault(name, path)
    return found


def check_node_layer_bundling() -> list[str]:
    """Flag a node bundling a dependency an allowlisted layer already provides.

    Two directions, both reported:

    - **Bundled AND declared** — the node names the layer *and* pins the
      distribution. The layer copy and the bundled copy will drift, and which one
      wins depends on ``sys.path`` order rather than on anything the author chose.
    - **Bundled, NOT declared** — the node is carrying a heavy native dependency
      the platform already builds. This is the case worth surfacing loudest:
      ``pyvips`` and a static ``ffmpeg`` are tens of megabytes against a capped
      artifact, and a centrally built layer is what gets patched when the
      underlying library has a CVE.

    Container nodes are skipped: they cannot attach layers, so bundling is
    correct for them and flagging it would be advice that must be ignored.
    """
    violations: list[str] = []
    if not _NODE_ROOT.is_dir():
        return violations

    container_dirs = {
        dockerfile.parent for dockerfile in _NODE_ROOT.rglob("Dockerfile*")
    }
    provided_by: dict[str, str] = {
        import_name: layer
        for layer, imports in NODE_ATTACHABLE_LAYER_PROVIDES.items()
        for import_name in imports
    }

    for manifest_path in sorted(_NODE_ROOT.rglob("node-manifest.json")):
        node_dir = manifest_path.parent
        if node_dir in container_dirs:
            continue
        bundled = _bundled_distributions(node_dir)
        if not bundled:
            continue
        declared = _declared_layers(manifest_path)
        for distribution, source in sorted(bundled.items()):
            import_name = _DISTRIBUTION_TO_IMPORT[distribution]
            layer = provided_by.get(import_name)
            if layer is None:
                continue
            if layer in declared:
                violations.append(
                    f"{source}: bundles '{distribution}' while the manifest also declares "
                    f"layer '{layer}', which provides '{import_name}'. Two copies drift "
                    f"independently and sys.path order decides which wins — drop the "
                    f"bundled dependency."
                )
            else:
                violations.append(
                    f"{source}: bundles '{distribution}', which the '{layer}' layer already "
                    f'provides. Declare "layers": ["{layer}"] in '
                    f"{manifest_path.relative_to(Path()) if manifest_path.is_absolute() else manifest_path} "
                    f"instead of bundling it — the layer is built and patched centrally, and "
                    f"a node artifact is size-capped."
                )
    return violations



#: A deploy-time handler string that names its module through a package, e.g.
#: ``runtime.api.handler.handler`` or ``modelctl_agent.handler.handler``.
_DOTTED_HANDLER_RE = re.compile(r"""["']((?:[A-Za-z_][A-Za-z0-9_]*\.)+)handler\.handler["']""")


def _package_loaded_handlers(repo_root: Path, handlers: list[Path]) -> set[Path]:
    """Handlers Lambda loads as a MODULE OF A PACKAGE, where relative imports resolve.

    The rule in ``check_handler_relative_imports`` is about ``handler="handler.handler"``,
    where Lambda loads ``handler.py`` as a top-level module. A function deployed as
    ``runtime.api.handler.handler`` loads it as ``runtime.api.handler`` instead, so its
    relative imports (including ``from ...errors import x``, which no absolute fallback can
    stand in for) are the correct form.

    A handler is exempt only when a deploy handler string in ``infra/`` or ``backend/src/``
    names it through a dotted package path that matches exactly ONE ``handler.py`` by path
    suffix, and every directory of that path has an ``__init__.py``. An ambiguous suffix
    (``api.handler.handler`` matches every domain's ``api/handler.py``) exempts nothing.
    """
    sources: list[Path] = []
    for directory in ("infra", "backend/src"):
        for path in (repo_root / directory).rglob("*.py"):
            parts = path.relative_to(repo_root).parts
            if "tests" in parts or "__pycache__" in parts or "node_modules" in parts:
                continue
            if path.name.startswith("test_"):
                continue
            sources.append(path)

    prefixes: set[str] = set()
    for path in sources:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        prefixes.update(match.rstrip(".") for match in _DOTTED_HANDLER_RE.findall(text))

    packaged: set[Path] = set()
    for prefix in sorted(prefixes):
        suffix = "/".join(prefix.split(".")) + "/handler.py"
        matches = [h for h in handlers if h.relative_to(repo_root).as_posix().endswith("/" + suffix)]
        if len(matches) != 1:
            continue
        handler = matches[0]
        package_dir = handler.parent
        depth = len(prefix.split("."))
        directories = [package_dir] + list(package_dir.parents)[: depth - 1]
        if all((directory / "__init__.py").is_file() for directory in directories):
            packaged.add(handler)
    return packaged


def check_handler_relative_imports() -> list[str]:
    """A Lambda ``handler.py`` must not rely on a relative import ALONE.

    ``handler="handler.handler"`` makes Lambda load ``handler.py`` as a TOP-LEVEL
    module, so ``from .logic import x`` raises at import time::

        Runtime.ImportModuleError: Unable to import module 'handler':
        attempted relative import with no known parent package

    That is a total failure of the function, and it is invisible until something
    invokes it — which for a stream consumer can be weeks. Two agents workers
    (``index_agents``, ``sync_to_agentcore``) shipped this way and crash-looped on
    every record, so the agents warm index was never populated at all.

    Nothing caught it because the two contexts DISAGREE: the test suite imports the
    same file as part of the ``{domain}.workers`` package, where the relative form
    is the one that resolves. A bare absolute import fixes Lambda and breaks the
    tests; a bare relative import does the reverse. The accepted form is therefore
    the absolute import with a relative fallback::

        try:
            from logic import x
        except ImportError:
            from .logic import x

    So this check flags a relative import only when the file has no absolute
    import of the same module to fall back from.
    """
    violations: list[str] = []
    repo_root = Path(__file__).resolve().parents[1]
    relative_re = re.compile(r"^\s*from\s+\.(?P<module>[A-Za-z_][A-Za-z0-9_]*)\s+import\s")
    absolute_re = re.compile(r"^\s*from\s+(?P<module>[A-Za-z_][A-Za-z0-9_]*)\s+import\s")
    handlers = sorted((repo_root / "backend" / "src").glob("*/**/handler.py"))
    packaged = _package_loaded_handlers(repo_root, handlers)

    for handler in handlers:
        if handler in packaged:
            continue
        lines = handler.read_text().splitlines()
        absolute_modules = {
            m.group("module") for line in lines if (m := absolute_re.match(line))
        }
        for i, line in enumerate(lines):
            match = relative_re.match(line)
            if match and match.group("module") not in absolute_modules:
                violations.append(
                    f"{handler.relative_to(repo_root)}:{i + 1}: relative import with no "
                    f"absolute fallback in a Lambda handler — Lambda loads handler.py as "
                    f"a top-level module, so this fails at runtime with "
                    f"ImportModuleError: {line.strip()}"
                )
    return violations


def check_ancestor_package_imports() -> list[str]:
    """A packaged module must not import through a package ABOVE its own asset root.

    Lambda unpacks the asset root flat at ``/var/task``, so a directory that sits above the
    root does not exist as a package at runtime. The test suite, which puts ``backend/src`` or
    ``backend/src/{domain}`` on ``sys.path``, resolves the very same import — so the two
    contexts disagree and a green suite proves nothing about whether the function can import
    at all.

    This has shipped twice:

    * ``schemas-api`` — root ``backend/src/schema/api``, three route modules importing
      ``from api.preconditions import ...``. **Every V2 route was dead**
      (``Runtime.ImportModuleError: No module named 'api'``) with 3178 schema tests passing.
    * ``block-mapping-fanout`` — root ``backend/src/search/workers/apply_block_mapping``, the
      handler importing ``from workers.apply_block_mapping.logic import ...``. Same error, same
      total failure, caught only because a deployed publish produced no mapping.

    The rule is mechanical: for a module under asset root ``R``, an absolute import whose first
    segment is a path component of ``R`` cannot resolve at runtime. Note what is deliberately
    NOT flagged — ``domain``, ``infra`` and ``shared_utilities`` come from LAYERS mounted at
    ``/opt/python``, so they are importable and are the intended way to reach shared code.

    Parsed with ``ast`` rather than by regex, because the docstrings *in this repo* quote the
    offending import forms verbatim (including the one above) and a textual scan flags its own
    prose. Sibling of ``check_handler_relative_imports``: that one catches the relative form of
    the same disagreement, this one the absolute form.
    """
    violations: list[str] = []
    repo_root = Path(__file__).resolve().parents[1]
    src_root = repo_root / "backend" / "src"
    entry_re = re.compile(r"""entry\s*=\s*["'](backend/src/[A-Za-z0-9_/\-]+)["']""")

    #: Pre-existing violations, allowed to SHRINK and never to grow.
    #:
    #: These four modules under ``uploads/handlers/`` import ``uploads.*`` while shipping in an
    #: asset rooted at ``backend/src/uploads``. They are **unreachable today**: the only entry
    #: point is ``api.handler.handler`` and nothing in the ``api`` package imports them, so the
    #: broken imports are never executed. They are a loaded trap rather than a live defect —
    #: wiring any of them as a handler kills that function at import — which is why they are
    #: recorded here instead of deleted or silently excluded. Listed by FILE, because the exact
    #: line numbers would churn on any edit and a stale number would mask a new violation in a
    #: file already on the list.
    known_unreachable = {
        "backend/src/uploads/handlers/complete.py",
        "backend/src/uploads/handlers/presigned_url.py",
        "backend/src/uploads/handlers/sign_part.py",
        "backend/src/uploads/handlers/abort.py",
    }

    roots: set[str] = set()
    for directory in ("infra/constructs", "infra/stacks"):
        for filepath in (repo_root / directory).rglob("*.py"):
            if "__pycache__" in str(filepath):
                continue
            roots.update(entry_re.findall(filepath.read_text()))

    for root_rel in sorted(roots):
        root = repo_root / root_rel
        if not root.is_dir():
            continue
        try:
            forbidden = set(root.relative_to(src_root).parts)
        except ValueError:  # pragma: no cover - entry outside backend/src
            continue

        for module in sorted(root.rglob("*.py")):
            # Test modules are never a Lambda entry point, and some ship inside an asset
            # (`pipelines/api/routes/test_toggle_pipeline.py`) where the packaging excludes
            # do not reach them. Their imports are resolved by the suite's `sys.path`, which
            # is the context they run in.
            if (
                "__pycache__" in str(module)
                or "tests" in module.parts
                or module.name.startswith("test_")
            ):
                continue
            try:
                tree = ast.parse(module.read_text())
            except SyntaxError:  # pragma: no cover
                continue
            # Imports in an `except ImportError:` arm are the FALLBACK half of the accepted
            # dual-context shape (`from routes.x import y` / `from pipelines.api.routes.x
            # import y`). That arm is deliberately unresolvable under Lambda's flat layout —
            # it exists for the test layout — so flagging it would condemn the very idiom
            # `check_handler_relative_imports` prescribes.
            fallback_nodes: set[int] = set()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Try):
                    continue
                for handler in node.handlers:
                    names = []
                    if isinstance(handler.type, ast.Name):
                        names = [handler.type.id]
                    elif isinstance(handler.type, ast.Tuple):
                        names = [e.id for e in handler.type.elts if isinstance(e, ast.Name)]
                    elif handler.type is None:
                        names = ["ImportError"]  # bare except
                    if "ImportError" not in names and "ModuleNotFoundError" not in names:
                        continue
                    arm_imports = [
                        inner
                        for inner in ast.walk(handler)
                        if isinstance(inner, (ast.Import, ast.ImportFrom))
                    ]
                    for inner in arm_imports:
                        fallback_nodes.add(id(inner))
                    # The mirrored shape: the package-qualified import is the TRY body (it
                    # resolves under the suite's layout) and the flat sibling import is the
                    # ``except ImportError`` arm that Lambda falls into, because the missing
                    # ancestor package raises ModuleNotFoundError. Either order resolves in
                    # both contexts; what is never accepted is a try body with NO fallback
                    # import, so the body is exempt only when this arm holds imports.
                    if arm_imports:
                        for stmt in node.body:
                            for inner in ast.walk(stmt):
                                if isinstance(inner, (ast.Import, ast.ImportFrom)):
                                    fallback_nodes.add(id(inner))

            for node in ast.walk(tree):
                if id(node) in fallback_nodes:
                    continue
                heads: list[str] = []
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    heads.append(node.module.split(".")[0])
                elif isinstance(node, ast.Import):
                    heads.extend(alias.name.split(".")[0] for alias in node.names)
                for head in heads:
                    # A standard-library import is never "through a directory above the
                    # root": the directory is absent at /var/task, so the name resolves to the
                    # stdlib (``collections.abc`` in the ``collections`` domain).
                    if head in sys.stdlib_module_names:
                        continue
                    if head in forbidden:
                        if str(module.relative_to(repo_root)) in known_unreachable:
                            continue
                        violations.append(
                            f"{module.relative_to(repo_root)}:{node.lineno}: imports through "
                            f"'{head}', a directory ABOVE the Lambda asset root '{root_rel}' "
                            "that does not exist at /var/task. Import the flat sibling instead."
                        )

    return violations


def main() -> int:
    all_violations: list[str] = []
    files = find_python_files()

    if not files:
        print("No Python files found in infra/constructs/ or infra/stacks/")
        return 0

    for filepath in files:
        content = filepath.read_text()
        lines = content.splitlines()

        all_violations.extend(check_domain_root_entries(filepath, lines))
        all_violations.extend(check_exclude_patterns(filepath, content, lines))

    all_violations.extend(check_node_layer_bundling())
    all_violations.extend(check_handler_relative_imports())
    all_violations.extend(check_ancestor_package_imports())

    if all_violations:
        print(
            f"\n❌ Lambda packaging lint: {len(all_violations)} violation(s) found:\n"
        )
        for v in all_violations:
            print(f"  {v}")
        print(
            "\nMigrated domains must use handler-only entry paths "
            "(e.g., backend/src/{domain}/api) and include domain/**/infra/** in excludes. "
            "Nodes must declare a platform layer rather than bundling what it provides."
            "A handler.py must use absolute imports (from logic import x)."
        )
        return 1

    print(
        "✓ Lambda packaging lint passed — no domain-root entry regressions and no node "
        "bundling a layer-provided dependency"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
