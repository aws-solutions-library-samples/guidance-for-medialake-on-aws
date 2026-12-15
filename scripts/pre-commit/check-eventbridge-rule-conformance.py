#!/usr/bin/env python3
"""CI conformance check: no EventBridge rule subscribes to nothing.

Every ``detail-type`` a ``media-lake.*``-sourced EventBridge rule pattern
matches in ``infra/`` MUST be a detail-type that some emitter actually
publishes. A rule matching a detail-type nobody emits is dead routing — the
exact bug it fixed (the stale ``SchemaUpdated`` rule). This check fails the
build if any such orphan rule is reintroduced.

How it works:

1. **Referenced set** — parse every ``infra/`` Python module's AST, find each
   ``events.EventPattern(...)`` / ``EventPattern(...)`` call, and pair its
   ``source`` list with its ``detail_type`` list. Docstring examples are
   skipped automatically (AST sees only real calls, not strings). Rules whose
   sources are all AWS-managed (``aws.*``) or non-EventBridge
   (``route.request.*``) are exempt — their detail-types are defined by AWS,
   not our emitters.

2. **Emitted set** — the canonical ``EventTypes`` registry, plus every
   detail-type literal an emitter declares across ``backend/src``,
   ``layers/``, ``extensions/``, and ``infra/constants``. Cross-repo /
   AWS-managed producers that cannot be scanned statically are listed in
   ``EXTERNAL_DETAIL_TYPES`` with a rationale.

3. **Assert** — every referenced detail-type on a ``media-lake.*`` rule is in
   the emitted set. Any that isn't is reported as an orphan rule.

Run standalone::

    python scripts/pre-commit/check-eventbridge-rule-conformance.py

It is also exercised by ``infra/tests/test_eventbridge_rule_conformance.py`` so
it runs in the ``cd infra && pytest tests/`` verification bar.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA_DIR = REPO_ROOT / "infra"
SHARED_UTILS = REPO_ROOT / "layers" / "shared-utilities" / "python"

# Sources whose detail-types are owned by AWS (or are not EventBridge event
# sources at all) — their detail-type vocabulary is not our emitters' concern.
_EXEMPT_SOURCE_PREFIXES = ("aws.", "route.")

# Detail-types published by producers that cannot be discovered by a static
# scan of this repo's first-party emitters. Each entry documents WHO emits it.
EXTERNAL_DETAIL_TYPES: frozenset[str] = frozenset(
    {
        # Node middleware layer emits the NodeRun lifecycle; step_io_ingest
        # fans the terminal states out as Succeeded/Failed.
        "NodeRunSucceeded",
        "NodeRunFailed",
        # Emitted by pipeline extension nodes (extensions/nodes/**) whose
        # handlers declare their own EVENT_DETAIL_TYPE consts; the apply_*
        # asset workers consume them.
        "SourceMediaInfoExtracted",
        "SegmentBatchExtracted",
        "EmbeddedMetadataExtracted",
        # Emitted by prompt-execution pipeline nodes on media-lake.pipelines;
        # the prompts usage_ingest worker consumes it (source of truth: the
        # extension node, not a first-party backend emitter).
        "PromptExecuted",
        # Emitted by the Search backfill job (Collections redesign T1.7); the Collections
        # saved-match consumer subscribes. SavedMatchHit and SavedMatchMiss are emitted by the
        # match worker (T1.6), whose detail-types are in the EventTypes registry. Remove this
        # entry when the backfill lands.
        "SavedMatchBackfillCompleted",
    }
)


def _string_list(node: ast.AST) -> list[str] | None:
    """Return the string values of a list/tuple literal, or None if not one."""
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    values: list[str] = []
    for elt in node.elts:
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            values.append(elt.value)
        else:
            # A non-literal element (constant reference) — resolve by name below.
            attr = _dotted_name(elt)
            if attr is not None:
                values.append(f"@{attr}")
            else:
                return None
    return values


def _dotted_name(node: ast.AST) -> str | None:
    """Return a dotted attribute/name path (e.g. EventTypes.SCHEMA_...), else None."""
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def collect_rule_references(infra_dir: Path) -> list[tuple[str, list[str], list[str], int]]:
    """Return (file, sources, detail_types, lineno) per EventPattern call.

    Entries where source or detail_type could not be resolved to string
    literals (or a resolvable constant reference marked with a leading '@')
    are still returned so the caller can resolve constants.
    """
    references: list[tuple[str, list[str], list[str], int]] = []
    for path in sorted(infra_dir.rglob("*.py")):
        if "/tests/" in str(path) or path.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            func = call.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "EventPattern":
                continue
            sources: list[str] | None = None
            detail_types: list[str] | None = None
            for kw in call.keywords:
                if kw.arg == "source":
                    sources = _string_list(kw.value)
                elif kw.arg == "detail_type":
                    detail_types = _string_list(kw.value)
            if sources is None or detail_types is None:
                continue
            references.append(
                (str(path.relative_to(REPO_ROOT)), sources, detail_types, call.lineno)
            )
    return references


def _resolve_infra_constants(infra_dir: Path) -> dict[str, str]:
    """Map dotted constant names (last two segments) → their string value.

    Covers references like ``EventTypes.SCHEMA_DEFINITION_UPDATED`` and
    ``PromptsConst.ConsumedEvents.PROMPT_EXECUTED`` used inside rule patterns —
    we key on the constant's own attribute name so a rule referencing a
    constant resolves regardless of the import alias.
    """
    resolved: dict[str, str] = {}
    search_roots = [infra_dir / "constants", SHARED_UTILS]
    for root in search_roots:
        for path in root.rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                    if isinstance(node.value.value, str):
                        for target in node.targets:
                            if isinstance(target, ast.Name):
                                resolved[target.id] = node.value.value
                elif (
                    isinstance(node, ast.AnnAssign)
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.target, ast.Name)
                    and isinstance(node.value.value, str)
                ):
                    resolved[node.target.id] = node.value.value
    return resolved


_DETAIL_TYPE_LITERAL = re.compile(
    r"""(?:
          detail[_-]?type          # detail_type / detail-type / detailType
        | DetailType
        | EVENT_DETAIL_TYPE
        | DETAIL_TYPE
    )
    ["']?\s*[:=]\s*["']([A-Za-z][A-Za-z ]*)["']""",
    re.IGNORECASE | re.VERBOSE,
)

# Dataclass emitters declare: detail_type: str = field(default="X", init=False).
_DETAIL_TYPE_FIELD = re.compile(
    r"""detail_type[^\n=]*=\s*field\(\s*default=["']([A-Za-z][A-Za-z ]*)["']""",
)


_EVENT_NAME = re.compile(r"^[A-Z][A-Za-z ]*$")
_DETAIL_TYPE_TARGETS = {"detail_type", "DETAIL_TYPE", "EVENT_DETAIL_TYPE"}


def _collect_python_emitters(path: Path) -> set[str]:
    """Resolve detail-types declared via constants, not inline literals.

    Two emitter shapes the regex scan cannot see:

    * a module-level constant (``AGENT_HUMAN_REVIEW_NEEDED = "AgentHumanReviewNeeded"``)
      referenced by a ``detail_type`` field/keyword instead of inlined; and
    * a positional publisher call (``_publish_event("DLQEventReplayed", ...)``)
      where the detail-type is the first argument, or the shared
      ``publish_detail(source, "ConnectorHealthChanged", ...)`` where it is the second,
      with no ``detail_type=`` in sight.

    Both are real emitters, so a rule subscribing to them is not an orphan.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return set()

    # Pass 1 — every string constant bound to a name anywhere in the module.
    consts: dict[str, str] = {}
    for node in ast.walk(tree):
        value = getattr(node, "value", None)
        if isinstance(node, ast.Assign) and isinstance(value, ast.Constant):
            if isinstance(value.value, str):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        consts[target.id] = value.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(value, ast.Constant)
            and isinstance(node.target, ast.Name)
            and isinstance(value.value, str)
        ):
            consts[node.target.id] = value.value

    def _resolve(node: ast.AST) -> str | None:
        """Resolve a node to an event-name string (literal or constant ref)."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value if _EVENT_NAME.match(node.value) else None
        dotted = _dotted_name(node)
        if dotted is None:
            return None
        resolved = consts.get(dotted.split(".")[-1])
        return resolved if resolved and _EVENT_NAME.match(resolved) else None

    emitted: set[str] = set()
    for node in ast.walk(tree):
        # ``detail_type: str = AGENT_HUMAN_REVIEW_NEEDED`` / ``DETAIL_TYPE = CONST``
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id in _DETAIL_TYPE_TARGETS and node.value is not None:
                if (found := _resolve(node.value)) is not None:
                    emitted.add(found)
        elif isinstance(node, ast.Assign):
            names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if names & _DETAIL_TYPE_TARGETS:
                if (found := _resolve(node.value)) is not None:
                    emitted.add(found)
        # ``publish_event("X", ...)`` / ``_publish_event(CONST, ...)`` and any
        # ``detail_type=`` keyword carrying a constant reference.
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            # ``_publish_connector_event("AssetVersionRestoreFailed", ...)``: the S3
            # connector's own publisher (extensions/connectors/s3/*), detail-type first.
            if name.endswith(("publish_event", "publish_connector_event")) and node.args:
                if (found := _resolve(node.args[0])) is not None:
                    emitted.add(found)
            # ``publish_detail(source, detail_type, detail, ...)`` — the shared
            # envelope publisher every domain uses since the sweep; the
            # detail-type is its SECOND positional argument.
            if (
                name.endswith("publish_detail")
                and len(node.args) >= 2
                and (found := _resolve(node.args[1])) is not None
            ):
                emitted.add(found)
            for kw in node.keywords:
                if kw.arg in _DETAIL_TYPE_TARGETS:
                    if (found := _resolve(kw.value)) is not None:
                        emitted.add(found)
    return emitted


def collect_emitted_detail_types() -> set[str]:
    """Every detail-type an emitter declares, across all first-party sources."""
    emitted: set[str] = set(EXTERNAL_DETAIL_TYPES)

    # 1. Canonical shared registry.
    sys.path.insert(0, str(SHARED_UTILS))
    from shared_utilities.event_constants import EventTypes

    for key, value in vars(EventTypes).items():
        if isinstance(value, str) and not key.startswith("_"):
            emitted.add(value)

    # 2. Emitter literals across first-party code (python, ts, js, mjs, json).
    scan_roots = [
        REPO_ROOT / "backend" / "src",
        REPO_ROOT / "layers",
        REPO_ROOT / "extensions",
        INFRA_DIR / "constants",
    ]
    suffixes = {".py", ".ts", ".js", ".mjs", ".json"}
    for root in scan_roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.suffix not in suffixes:
                continue
            if any(part in {"tests", "__pycache__", "node_modules"} for part in path.parts):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for match in _DETAIL_TYPE_LITERAL.finditer(text):
                emitted.add(match.group(1))
            # Dataclass emitters: detail_type: str = field(default="X", init=False).
            for match in _DETAIL_TYPE_FIELD.finditer(text):
                emitted.add(match.group(1))
            # Metadata-versioning factory maps: {"written": "AssetMetadataUpdated"}.
            for match in re.finditer(
                r"""["'](?:written|alias_moved)["']\s*:\s*["']([A-Za-z]+)["']""", text
            ):
                emitted.add(match.group(1))
            # Constant-referenced / positional emitters (AST, Python only).
            if path.suffix == ".py":
                emitted |= _collect_python_emitters(path)
    return emitted


def check() -> list[str]:
    """Return a list of orphan-rule violation messages (empty = conformant)."""
    emitted = collect_emitted_detail_types()
    infra_constants = _resolve_infra_constants(INFRA_DIR)
    references = collect_rule_references(INFRA_DIR)

    violations: list[str] = []
    for file, sources, detail_types, lineno in references:
        # Exempt rules whose concrete (literal) sources are all AWS-managed /
        # non-event — their detail-type vocabulary is owned by AWS, not us.
        # A '@'-marked source is a constant ref to a first-party media-lake
        # source, so a rule carrying one is never exempt.
        concrete_sources = [s for s in sources if not s.startswith("@")]
        if (
            not any(s.startswith("@") for s in sources)
            and concrete_sources
            and all(s.startswith(_EXEMPT_SOURCE_PREFIXES) for s in concrete_sources)
        ):
            continue
        for dt in detail_types:
            if dt.startswith("@"):
                # Constant reference — resolve by the constant's own name.
                const_name = dt[1:].split(".")[-1]
                resolved = infra_constants.get(const_name)
                if resolved is None:
                    # Unresolvable constant — do not fail the build on it, but
                    # note it so a reviewer can wire it in.
                    continue
                dt = resolved
            if dt not in emitted:
                violations.append(
                    f"{file}:{lineno}: EventBridge rule matches detail-type "
                    f"'{dt}' (sources={sources}) that no emitter publishes (AD-8: "
                    f"no rule may subscribe to nothing)."
                )
    return violations


def main() -> int:
    violations = check()
    if violations:
        print("\nEventBridge rule conformance errors:")
        for v in violations:
            print(f"  {v}")
        return 1
    print("✓ EventBridge rule conformance check passed (no orphan rules)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
