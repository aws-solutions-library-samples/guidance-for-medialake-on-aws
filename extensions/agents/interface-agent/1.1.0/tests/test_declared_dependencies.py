"""Every third-party module the server imports must be a declared dependency.

This exists because it was missed. `ag-ui-strands` was imported by `server.py` but
absent from `requirements.txt`, and nothing caught it: the import is lazy (inside
the run path) so `import server` succeeded, and the test harness stubs the heavy
libraries so the suite passed too. It surfaced only as a `ModuleNotFoundError`
delivered to the browser as a RUN_ERROR on the first real turn against the
deployed container.

The container is built from requirements.txt alone, so that file — not the local
venv — is the only thing that decides whether an import resolves in production.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

#: Import name -> distribution name, where they differ.
_DIST_FOR_MODULE = {
    "ag_ui": "ag-ui-strands",
    "ag_ui_strands": "ag-ui-strands",
    "bedrock_agentcore": "bedrock-agentcore",
    "strands": "strands-agents",
    "yaml": "pyyaml",
}

#: Modules that ship with Python or are provided by the runtime, not pip.
_STDLIB_OR_PROVIDED = {
    "__future__",
    "abc",
    "asyncio",
    "base64",
    "collections",
    "contextlib",
    "copy",
    "dataclasses",
    "datetime",
    "decimal",
    "enum",
    "functools",
    "hashlib",
    "http",
    "importlib",
    "inspect",
    "io",
    "itertools",
    "json",
    "logging",
    "math",
    "os",
    "pathlib",
    "queue",
    "random",
    "re",
    "shutil",
    "string",
    "sys",
    "tempfile",
    "threading",
    "time",
    "traceback",
    "types",
    "typing",
    "urllib",
    "uuid",
    "warnings",
    "concurrent",
    "secrets",
    "textwrap",
    "unicodedata",
    "zoneinfo",
    "botocore",
    "contextvars",
    "signal",
    "socket",
    "struct",
    "subprocess",
}


def _declared_distributions() -> set[str]:
    text = (_ROOT / "requirements.txt").read_text(encoding="utf-8")
    names = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # strip extras, version specifiers and environment markers
        name = re.split(r"[\[<>=!;~ ]", line, maxsplit=1)[0]
        if name:
            names.add(name.lower().replace("_", "-"))
    return names


def _imported_top_level_modules() -> set[str]:
    """Top-level module names imported anywhere in src/, including lazy imports.

    Parsed with `ast` rather than by regex: a docstring sentence beginning "from one
    ..." reads exactly like an import to a line-based matcher, and did.
    """
    import ast

    mods: set[str] = set()
    for path in (_ROOT / "src").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mods.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                # level > 0 is a relative import — local by definition.
                if not node.level and node.module:
                    mods.add(node.module.split(".")[0])
    return mods


def _local_modules() -> set[str]:
    return {p.stem for p in (_ROOT / "src").glob("*.py")}


def test_every_imported_third_party_module_is_declared():
    declared = _declared_distributions()
    local = _local_modules()
    missing: list[str] = []

    for module in sorted(_imported_top_level_modules()):
        if module in _STDLIB_OR_PROVIDED or module in local:
            continue
        dist = _DIST_FOR_MODULE.get(module, module).lower().replace("_", "-")
        if dist not in declared:
            missing.append(f"{module} (expected distribution '{dist}')")

    assert missing == [], (
        f"imported but not in requirements.txt — the container will not have these: {missing}"
    )


def test_ag_ui_strands_is_pinned_not_floored():
    """The library owns the wire format the separately-deployed frontend parses.

    A floor would let a minor bump change event shapes under a client that was not
    redeployed with it, so this one is pinned deliberately.
    """
    text = (_ROOT / "requirements.txt").read_text(encoding="utf-8")
    line = next(
        (ln.strip() for ln in text.splitlines() if ln.strip().lower().startswith("ag-ui-strands")),
        "",
    )
    assert line, "ag-ui-strands is not declared at all"
    assert "==" in line, f"ag-ui-strands must be pinned with ==, got: {line!r}"


def _pinned_version(distribution: str) -> tuple[int, ...]:
    text = (_ROOT / "requirements.txt").read_text(encoding="utf-8")
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        name, sep, version = line.partition("==")
        if sep and name.strip().lower() == distribution:
            return tuple(int(part) for part in version.strip().split(".") if part.isdigit())
    raise AssertionError(f"{distribution} is not pinned with == in requirements.txt")


def test_agentcore_memory_integration_matches_the_strands_pin():
    """bedrock-agentcore >= 1.23.1 needs strands-agents >= 1.56.0 at import time.

    From 1.23.1 the Strands memory integration that `server.py` imports
    (`AgentCoreMemorySessionManager`) imports `strands.experimental.bidi.hooks`
    (bedrock-agentcore #664), which first ships in strands-agents 1.56.0. The
    suite stubs both libraries, so only this check on the pins catches a pair
    that installs cleanly and then fails at container start-up. Verified in a
    clean venv on 2026-10-24: agentcore 1.24.2 fails on strands 1.55.1 and
    imports on 1.56.0 and 1.57.0; agentcore 1.23.0 imports on 1.55.1.
    """
    agentcore = _pinned_version("bedrock-agentcore")
    strands = _pinned_version("strands-agents")
    if agentcore >= (1, 23, 1):
        assert strands >= (1, 56, 0), (
            f"bedrock-agentcore {agentcore} imports strands.experimental.bidi.hooks; "
            f"strands-agents {strands} does not have it (needs >= 1.56.0)"
        )
    else:
        # The converse, measured the same way: bedrock-agentcore <= 1.23.0 imports
        # BidiAfterInvocationEvent from strands.experimental.hooks.events, which
        # every strands-agents >= 1.56.0 (1.56 to 1.62 tried) has removed.
        assert strands < (1, 56, 0), (
            f"bedrock-agentcore {agentcore} imports BidiAfterInvocationEvent from "
            f"strands.experimental.hooks.events; strands-agents {strands} removed it"
        )


def test_otel_set_is_forced_onto_the_fixed_api_and_adot_installs_without_deps():
    """ADOT runs on opentelemetry-api 1.45.2, against its own 1.44.0 pin.

    Every ADOT release pins opentelemetry-api==1.44.0 (GHSA-xcq7-p3pf-p88h). The
    maintainer chose to install the 1.45 line from ``requirements-otel.txt``
    and ADOT with ``--no-deps`` (2026-10-24); 1.45.2 / 0.66b2 since 1.45.1's
    CVE-2026-126360. If the
    Dockerfile stops installing that file, or installs ADOT with its dependencies,
    pip either fails to resolve or silently goes back to the vulnerable API.
    """
    dockerfile = (_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "-r /app/requirements-otel.txt" in dockerfile
    assert "--no-deps aws-opentelemetry-distro==" in dockerfile

    pins = {}
    for raw in (_ROOT / "requirements-otel.txt").read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("opentelemetry-"):
            name, sep, version = line.partition("==")
            assert sep, f"{line!r} must be pinned with =="
            pins[name.strip()] = version.strip()
    assert pins["opentelemetry-api"] == "1.45.2"
    assert pins["opentelemetry-sdk"] == pins["opentelemetry-api"]
    requirement_lines = [
        raw.split("#", 1)[0].strip()
        for raw in (_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    ]
    assert not any(line.startswith("aws-opentelemetry-distro") for line in requirement_lines), (
        "ADOT goes through the --no-deps step, not requirements.txt"
    )
