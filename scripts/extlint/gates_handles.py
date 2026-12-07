"""G15 — the handle contract holds, and shipped bodies reference fields that exist.

Four checks, each closing a hole the old `types: [str]` left open:

1. **Kinds are canonical.** A handle's `kinds` come from the closed
   :class:`HandleKind` vocabulary. The 45 invented strings are how `identity_overlay`
   and `face_identity_overlay` ended up unable to connect.

2. **The derived mirror agrees.** Nothing authors `types`; `derived_types` is its
   only writer. Same discipline as G4 for `parameters` → `config_schema`.

3. **Output fields are well-formed and described.** A field nobody can describe is
   a field nobody should be told to wire.

4. **Shipped references resolve.** Every ``{{nodes.<alias>.output.<path>}}`` in a
   shipped pipeline body must name a field the producing node declares. This is the
   check that makes authoring a schema worth something: it catches `output.segmnets`
   at lint time instead of at 3am in a failed execution.

The backlog is frozen, not ignored
----------------------------------
A producer that declares no schema cannot have its references checked. Those used to
be skipped silently, which let the backlog GROW: a new version that simply forgot its
declaration switched the check off for every body that adopted it, and the gate still
reported green. ``g15_pending_output_schemas.json`` (beside this module) now records the
backlog, and only shrinks:

* ``pending_producers`` — the ``node@version`` producers shipped bodies referenced,
  undeclared, when the list was cut. A reference into an unschemaed version NOT on it
  fails. An entry that has since declared a schema, is no longer referenced, or no
  longer exists fails too, so the list cannot quietly rot.
* ``known_unresolved`` — references G15 can check and that nothing produces. Each one
  reaches its node as literal ``{{...}}`` text. Recorded so they are counted and named
  instead of either failing every pipeline or being waved through; an entry that now
  resolves (or is gone) fails until it is removed.

Path semantics — the runtime's, not a guess
-------------------------------------------
* A parent of a declared path resolves (naming an object is legitimate).
* A ``*`` segment in a DECLARATION stands for a key the author chooses — a compound
  trigger's condition id, a manual run's parameter name.
* A producer whose ``category`` is ``trigger`` writes a ``trigger-output/`` payload,
  and the node variable resolver answers the snake_case spelling of every key in one
  (``asset_id`` for ``assetId``, at any depth). A reference may use either spelling.
  ``backend/tests/pipelines/test_trigger_output_schema.py`` resolves every shipped
  trigger reference through the real resolver, which is what keeps this rule honest.
* A REFERENCE may index a list (``items[0].title``, ``items[-1]``, ``items.0``) and end
  in ``?? <default>``; it may not contain ``*`` or an empty ``[]``, which the resolver
  does not match, so either is left as literal text at runtime. An index resolves
  against the declaration's ``[]`` path (``items[0].title`` → ``items[].title``).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from . import common
from .common import GateResult
from .gates_release import Context

#: `{{nodes.<alias>.output.<path>}}` — the reference authors write in a body. Wider
#: than the runtime pattern on purpose (``*``, ``[]``, whitespace), so a reference the
#: resolver would silently leave as text is SEEN here and reported, not skipped.
REFERENCE = re.compile(
    r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.([A-Za-z0-9_.\[\]*-]+?)(?:\s*\?\?\s*([^}]*?))?\s*\}\}"
)

#: What ``medialake_node_core.node_variable_resolver`` can actually resolve.
RUNTIME_PATH = re.compile(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+|\[-?[0-9]+\])*")

#: The ``?? <default>`` grammar the resolver accepts: a JSON SCALAR — a double-quoted
#: string without quotes or backslashes, a number, ``true``, ``false`` or ``null``. An
#: array or object default (``?? ["9x16"]``) is not in the grammar, so the resolver
#: leaves the whole reference as literal text — which is how a social-reframe body
#: reached MediaConvert with the string ``{{nodes.…aspect_ratios ?? ["9x16"]}}`` as a
#: ratio. Mirrors ``_NODES_PATTERN``'s default group in ``node_variable_resolver``.
RUNTIME_DEFAULT = re.compile(r'"[^"\\\\]*"|-?[0-9]+(?:\.[0-9]+)?|true|false|null')

_INDEX = re.compile(r"\[-?[0-9]+\]|\.-?[0-9]+(?=\.|$)")


def _schema_path(path: str) -> str:
    """``items[0].title`` / ``items.0.title`` → ``items.title``, the declared-path form."""
    return _INDEX.sub("", path)


WILDCARD = "*"

PENDING_FILE = Path(__file__).with_name("g15_pending_output_schemas.json")

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _snake(name: str) -> str:
    """The resolver's own alias rule (``node_variable_resolver._snake``)."""
    return _CAMEL_BOUNDARY.sub("_", name).lower()


def _handles(manifest: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    conns = manifest.get("connections") or {}
    return [(io, h) for io in ("inputs", "outputs") for h in (conns.get(io) or [])]


def _declared_paths(handle: dict[str, Any]) -> set[str]:
    """Every path a consumer may reference, including each prefix, ``[]`` removed.

    A body that reads `output.normalized.uri` is valid when the schema declares
    that path; a body that reads `output.normalized` is valid too, since naming a
    parent object is legitimate. Prefixes are therefore admitted explicitly.
    """
    paths: set[str] = set()
    for field in handle.get("output_schema") or []:
        parts = str(field.get("path", "")).replace("[]", "").split(".")
        for i in range(1, len(parts) + 1):
            paths.add(".".join(parts[:i]))
    return paths


def _segment_matches(ref: str, declared: str, *, trigger: bool) -> bool:
    return (
        declared == WILDCARD or ref == declared or (trigger and ref == _snake(declared))
    )


def _resolves(path: str, known: set[str], *, trigger: bool) -> bool:
    if path in known:
        return True
    parts = path.split(".")
    return any(
        len(decl_parts) == len(parts)
        and all(
            _segment_matches(r, d, trigger=trigger)
            for r, d in zip(parts, decl_parts, strict=True)
        )
        for decl_parts in (decl.split(".") for decl in known)
        if trigger or WILDCARD in decl_parts
    )


def _load_pending(result: GateResult) -> tuple[set[str], dict[tuple[str, str], str]]:
    """The frozen backlog, validated. Malformed → a finding and an empty list."""
    try:
        raw = json.loads(PENDING_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        result.add(PENDING_FILE, f"unreadable backlog file ({exc})")
        return set(), {}
    producers = raw.get("pending_producers")
    if not isinstance(producers, list) or not all(
        isinstance(p, str) for p in producers
    ):
        result.add(
            PENDING_FILE, "'pending_producers' must be a list of 'node@version' strings"
        )
        producers = []
    if producers != sorted(set(producers)):
        result.add(
            PENDING_FILE, "'pending_producers' must be sorted and free of duplicates"
        )
    known: dict[tuple[str, str], str] = {}
    for entry in raw.get("known_unresolved") or []:
        body, ref, why = entry.get("body"), entry.get("reference"), entry.get("why")
        if not (
            isinstance(body, str)
            and isinstance(ref, str)
            and isinstance(why, str)
            and why
        ):
            result.add(
                PENDING_FILE,
                f"known_unresolved entry needs body, reference, why: {entry}",
            )
            continue
        known[(body, ref)] = why
    return set(producers), known


def gate_g15_handles(ctx: Context) -> GateResult:
    result = GateResult(
        "G15",
        "handle kinds are canonical, the derived types mirror agrees, output fields "
        "are described, and shipped references resolve",
    )
    common.ensure_shared_utilities_on_path()
    handles_mod = common.nodes_handles()
    kinds_vocab = {k.value for k in handles_mod["HandleKind"]}
    handle_model = handles_mod["Handle"]
    derived_types = handles_mod["derived_types"]

    # --- 1–3: every node handle ------------------------------------------------
    #: (node_id, version) → {output name → declared paths}
    schemas: dict[tuple[str, str], dict[str, set[str]]] = {}
    #: every node version that exists, and the ones that produce trigger-output
    existing: set[tuple[str, str]] = set()
    triggers: set[tuple[str, str]] = set()
    described = undescribed = 0
    for version in ctx.versions:
        if version.family != "node" or not version.manifest.is_file():
            continue
        result.checked += 1
        try:
            data = common.load_json(version.manifest)
        except Exception:  # noqa: BLE001 — G1 owns unreadable manifests
            continue
        key = (data.get("node_id", ""), data.get("version", ""))
        existing.add(key)
        if data.get("category") == "trigger":
            triggers.add(key)
        per_node: dict[str, set[str]] = {}
        for io, raw in _handles(data):
            where = f"{io[:-1]} {raw.get('name', '?')!r}"
            if "types" in raw:
                result.add(
                    version.manifest,
                    f"{where}: authors `types`, which is derived from kinds + shape "
                    "(remove it; `derived_types` is the only writer)",
                )
                continue
            bad = [k for k in raw.get("kinds", []) if k not in kinds_vocab]
            if bad:
                result.add(
                    version.manifest,
                    f"{where}: kind(s) {bad} are not in the closed vocabulary "
                    f"{sorted(kinds_vocab)}",
                )
                continue
            try:
                handle = handle_model.model_validate(raw)
            except Exception as exc:  # noqa: BLE001
                result.add(
                    version.manifest, f"{where}: {common.pretty_validation_error(exc)}"
                )
                continue
            # 2. the mirror the rest of the system reads
            mirror = derived_types(handle)
            if not mirror or mirror[0] not in kinds_vocab:
                result.add(
                    version.manifest, f"{where}: derived types {mirror} are unusable"
                )
            # 3. described fields (the model enforces non-empty; count coverage)
            if io == "outputs" and "error" not in raw.get("kinds", []):
                if raw.get("output_schema"):
                    described += 1
                    per_node[raw["name"]] = _declared_paths(raw)
                else:
                    undescribed += 1
        if per_node:
            schemas[key] = per_node

    # --- 4: shipped bodies reference fields that exist -------------------------
    pending, known_unresolved = _load_pending(result)
    resources = common.REPO_ROOT / "extensions" / "templates" / "resources"
    bodies = sorted(resources.glob("*/*/*/body.json"))
    checked_refs = unresolved = known_hits = skipped = unknown_version = 0
    referenced_pending: Counter[str] = Counter()
    known_seen: set[tuple[str, str]] = set()
    for body_path in bodies:
        result.checked += 1
        try:
            raw_text = body_path.read_text(encoding="utf-8")
            body = json.loads(raw_text)
        except Exception:  # noqa: BLE001
            continue
        body_rel = body_path.parent.relative_to(resources).as_posix()
        alias_to_node: dict[str, tuple[str, str]] = {}
        #: A trigger's own ``eventParams`` (pipeline-level, ``domain.event_params``) are
        #: copied into the run's ``params`` by the trigger worker, so in THIS body
        #: ``output.params.<name>`` is declared by the declaration, not the manifest.
        alias_event_params: dict[str, set[str]] = {}
        for node in body.get("nodes", []) or []:
            alias = (node.get("alias") or node.get("instanceId") or "").strip()
            if alias and node.get("nodeType"):
                alias_to_node[alias] = (node["nodeType"], node.get("version", ""))
                declared_params = node.get("eventParams")
                if isinstance(declared_params, dict) and declared_params:
                    alias_event_params[alias] = {f"params.{name}" for name in declared_params}
        for match in REFERENCE.finditer(raw_text):
            alias, path, default = match.group(1), match.group(2), match.group(3)
            target = alias_to_node.get(alias)
            if target is None:
                continue  # PIPE_* validation owns unknown aliases
            reference = f"{{{{nodes.{alias}.output.{path}}}}}"
            if not RUNTIME_PATH.fullmatch(path):
                result.add(
                    body_path,
                    f"{reference} contains '*' or an empty '[]', which the node variable resolver "
                    "does not match — it reaches the node as literal text. Name the key "
                    "(replace * with the condition id / parameter name the body uses).",
                )
                continue
            # The body is scanned as raw JSON text, so a string default reads `\"x\"` here
            # and `"x"` to the resolver (which sees the decoded value).
            runtime_default = (
                default.strip().replace('\\"', '"') if default is not None else None
            )
            if runtime_default is not None and not RUNTIME_DEFAULT.fullmatch(
                runtime_default
            ):
                unresolved += 1
                entry = (body_rel, f"{alias}.{path}")
                if entry in known_unresolved:
                    # A superseded, immutable release that shipped with one: named here so
                    # it is counted, and removed from the ledger when the body goes.
                    known_seen.add(entry)
                    known_hits += 1
                    continue
                result.add(
                    body_path,
                    f"{reference} has a '?? {runtime_default}' default the node variable "
                    "resolver does not parse (only a double-quoted string, a number, true, "
                    "false or null) — the whole reference reaches the node as literal text. "
                    "Use a scalar default, or none when the upstream always sets the value.",
                )
                continue
            if target not in existing:
                unknown_version += (
                    1  # G14 / PIPE_* own pins to versions that do not exist
                )
                continue
            producer = f"{target[0]}@{target[1]}"
            per_node = schemas.get(target)
            if not per_node:
                if producer in pending:
                    skipped += 1
                    referenced_pending[producer] += 1
                    continue
                result.add(
                    body_path,
                    f"reads {reference} from {producer}, which declares no output_schema "
                    "and is not on G15's pending list — declare it from the handler's real "
                    "return (and hold it there with medialake_node_core.output_contract."
                    "assert_output_matches_manifest). The pending list only shrinks.",
                )
                continue
            checked_refs += 1
            # A reference does not name its handle, so it resolves against the
            # union of the node's declared outputs.
            known: set[str] = set()
            for paths in per_node.values():
                known |= paths
            if target in triggers:
                known |= alias_event_params.get(alias, set())
            if _resolves(_schema_path(path), known, trigger=target in triggers):
                continue
            unresolved += 1
            entry = (body_rel, f"{alias}.{path}")
            if entry in known_unresolved:
                known_seen.add(entry)
                known_hits += 1
                continue
            result.add(
                body_path,
                f"reads {reference}, which {producer} does not declare "
                f"(declared: {sorted(known)[:6]}…)",
            )

    # --- the backlog may only shrink -------------------------------------------
    for producer in sorted(pending):
        node_id, _, version = producer.partition("@")
        if (node_id, version) not in existing:
            why = "is not a node version that exists"
        elif (node_id, version) in schemas:
            why = "now declares an output_schema"
        elif producer not in referenced_pending:
            why = "is no longer referenced by any shipped body"
        else:
            continue
        result.add(
            PENDING_FILE, f"pending producer {producer} {why} — remove it from the list"
        )
    for entry in sorted(set(known_unresolved) - known_seen):
        result.add(
            PENDING_FILE,
            f"known_unresolved {entry[1]!r} in {entry[0]} now resolves or is no longer "
            "referenced — remove it from the list",
        )

    result.note = (
        f"output field schemas: {described} declared, {undescribed} to author; "
        f"references: {checked_refs} checked against a schema "
        f"({unresolved} unresolved, of which {known_hits} known), "
        f"{skipped} into {len(referenced_pending)} pending producers, "
        f"{unknown_version} into versions that do not exist"
    )
    return result
