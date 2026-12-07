"""G16 — what one shipped pipeline WRITES to durable asset state, another READS back.

Why a gate
----------
Pipelines that never reference each other meet only through durable asset state: a
producer writes a metadata namespace, a consumer triggers on it
(``asset-conditions-trigger``) and reads it back (``load-output``). Nothing in a single
body spans that seam, so G15 — which resolves ``{{nodes.x.output.y}}`` within one body —
cannot see it, and each side's own tests pin their OWN literal. The two sides here use
different spellings (the producer writes ``transcript_key``, the consumers read
``transcriptKey``) and agree only because ``load-output`` passes a pinned MetaVersion
through ``snake_to_camel_keys``. Rename the producer's key and every suite stays green
while every consumer fails at run time. This gate is the join.

What the templates already say
------------------------------
A body already states what it writes (an ``update-asset-metadata`` node's namespace and
``metadata`` keys), what it waits on (a compound trigger's conditions) and what it reads
(a ``load-output`` node's namespace and field names). So this gate INFERS the seam from
the bodies rather than asking templates to declare it a second time: a separate
writes/reads declaration would be one more copy of the same fact, free to drift from the
body it describes — the defect class this gate exists to remove.

Checks
------
1. Every ``load-output`` read of an asset-metadata namespace names a key some shipped body
   writes to that namespace, in either spelling — resolved with the REAL normaliser.
2. For the NEWEST version of every pipeline: each such read names a key the NEWEST version
   of some pipeline writes. (1) is satisfied by any historical writer; this is the check
   that the pair which actually ships together agrees.
3. The case bridge those reads depend on is still in every ``load-output`` that does
   pinned reads.
4. Every metadata condition a compound trigger waits on names a namespace some shipped body
   writes. A trigger waiting on a namespace nobody writes never fires, and says nothing.
   A namespace that is a whole import variable (``${name}``) is left to the importer: its
   value, such as a schema's block id, exists only in a deployment. A writer counts
   whatever form its write takes, inline ``metadata`` or a whole object (``sourcePath``),
   so a ``{{ref:<logical id>}}`` namespace matches a writer that names the same ref.
5. Every ``{{nodes.<trigger>.output.conditions.<id>.<field>}}`` names a condition THAT body's
   trigger declares, and a field the trigger publishes for that condition's KIND — read off
   ``trigger_conditions.snapshot``, the function that writes it. (G15 accepts any id and
   the union of both kinds' fields; this is the per-body, per-kind check.)

The functions below take bodies as data so the rules can be exercised on synthetic input
(``backend/tests/guardrails/test_g16_durable_state.py``); :func:`gate_g16_durable_state`
only feeds them the shipped tree.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import common
from .common import GateResult
from .gates_release import Context

#: ``(resource, version, body)`` — ``resource`` is ``<type>/<id>``, e.g. ``pipelines/x``.
Body = tuple[str, str, dict[str, Any]]

TRIGGER_REF = re.compile(
    r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.conditions\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_]+)\s*\}\}"
)

_RESOURCES = common.REPO_ROOT / "extensions" / "templates" / "resources"
_CORE = (
    common.REPO_ROOT
    / "layers"
    / "node-middleware-python"
    / "python"
    / "medialake_node_core"
)
_TRIGGER_CONDITIONS = (
    common.REPO_ROOT
    / "backend"
    / "src"
    / "pipelines"
    / "domain"
    / "trigger_conditions.py"
)
_LOAD_OUTPUT = common.REPO_ROOT / "extensions" / "nodes" / "load-output"

_READ_FIELDS = ("bucketField", "keyField", "uriField")

#: A whole value that is one import variable, e.g. ``${content_routing_namespace_id}``.
_IMPORT_VARIABLE = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")


def _is_import_variable(value: Any) -> bool:
    """True for a value only the importer knows, such as a schema's minted block id.

    Check 4 cannot resolve it: the namespace exists only once a deployment imports the
    schema, the same blind spot this gate already has for a ``metadata-trigger``.
    """
    return isinstance(value, str) and bool(_IMPORT_VARIABLE.match(value))


def _load_by_path(name: str, path: Path) -> Any:
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@lru_cache(maxsize=1)
def snake_to_camel_keys() -> Callable[[Any], Any]:
    """The normaliser ``load-output`` applies to a pinned read (needs botocore)."""
    return _load_by_path(
        "_extlint_node_core_assets", _CORE / "assets.py"
    ).snake_to_camel_keys


@lru_cache(maxsize=1)
def trigger_conditions() -> Any:
    """``pipelines/domain/trigger_conditions.py`` — stdlib only, so loaded by path."""
    return _load_by_path("_extlint_trigger_conditions", _TRIGGER_CONDITIONS)


def _semver(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return (-1,)


def shipped_bodies() -> list[Body]:
    out: list[Body] = []
    for path in sorted(_RESOURCES.glob("*/*/*/body.json")):
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # G1 owns unreadable bodies
        resource = path.parent.parent.relative_to(_RESOURCES).as_posix()
        out.append((resource, path.parent.name, body))
    return out


#: Superseded bodies reading a trigger field the platform no longer publishes
#: (``g15_pending_output_schemas.json`` ``no_longer_published``, shared with the trigger
#: output test, which fails an entry that now resolves).
_KNOWN_FILE = Path(__file__).with_name("g15_pending_output_schemas.json")


@lru_cache(maxsize=1)
def _known_unresolved() -> frozenset[tuple[str, str]]:
    raw = json.loads(_KNOWN_FILE.read_text(encoding="utf-8"))
    return frozenset(
        (e["body"], e["reference"]) for e in raw.get("no_longer_published", [])
    )


def newest(bodies: Iterable[Body]) -> list[Body]:
    """The newest version of each resource."""
    best: dict[str, Body] = {}
    for item in bodies:
        current = best.get(item[0])
        if current is None or _semver(item[1]) > _semver(current[1]):
            best[item[0]] = item
    return sorted(best.values())


def writes(bodies: Iterable[Body]) -> dict[str, set[str]]:
    """namespace -> keys written at the asset grain, across ``bodies``.

    A write whose document comes from ``sourcePath`` (an upstream node's output) names its
    namespace but not its keys at lint time: the namespace is recorded with no keys, so a
    trigger waiting on it counts as waiting on something real while reads of its keys stay
    unverified.
    """
    written: dict[str, set[str]] = defaultdict(set)
    for _r, _v, body in bodies:
        for node in body.get("nodes") or []:
            cfg = node.get("configuration") or {}
            if (
                node.get("nodeType") != "update-asset-metadata"
                or cfg.get("grain", "asset") != "asset"
                or not cfg.get("namespace")
            ):
                continue
            if isinstance(cfg.get("metadata"), dict):
                written[cfg["namespace"]] |= set(cfg["metadata"])
            elif cfg.get("sourcePath"):
                written[cfg["namespace"]] |= set()
    return written


def written_namespaces(bodies: Iterable[Body]) -> set[str]:
    """Every namespace some body writes at the asset grain, in any form.

    :func:`writes` indexes the keys an inline ``metadata`` dict names, so a writer that
    stores a whole upstream object (``sourcePath``) is absent from it. A trigger waits on
    the namespace, not on keys, so check 4 asks this instead. Content Routing writes
    ``{{ref:schema.content.routing}}`` that way, and a trigger that waits on the same ref
    meets it once both refs resolve to the schema's block id at import.
    """
    out: set[str] = set()
    for _r, _v, body in bodies:
        for node in body.get("nodes") or []:
            cfg = node.get("configuration") or {}
            if (
                node.get("nodeType") == "update-asset-metadata"
                and cfg.get("grain", "asset") == "asset"
                and cfg.get("namespace")
            ):
                out.add(cfg["namespace"])
    return out


def readable(keys: set[str], normalise: Callable[[Any], Any]) -> set[str]:
    """Every spelling a ``load-output`` reader can resolve a stored key under."""
    return keys | set(normalise(dict.fromkeys(keys)))


def reads(bodies: Iterable[Body]) -> list[tuple[str, str, str, str]]:
    """``(who, namespace, config key, field)`` for every load-output asset-metadata read."""
    out = []
    for resource, version, body in bodies:
        for node in body.get("nodes") or []:
            cfg = node.get("configuration") or {}
            if (
                node.get("nodeType") != "load-output"
                or cfg.get("source") != "asset_metadata"
            ):
                continue
            namespace = cfg.get("metadataNamespace")
            for key in _READ_FIELDS:
                if cfg.get(key) and namespace:
                    out.append(
                        (
                            f"{resource}/{version}:{node.get('alias')}",
                            namespace,
                            key,
                            cfg[key],
                        )
                    )
    return out


def compound_triggers(
    bodies: Iterable[Body],
) -> list[tuple[str, str, dict[str, Any], str]]:
    """``(who, trigger alias, trigger config, raw body text)``."""
    out = []
    for resource, version, body in bodies:
        raw = json.dumps(body)
        for node in body.get("nodes") or []:
            if node.get("nodeType") == "asset-conditions-trigger":
                alias = node.get("alias") or node.get("instanceId") or ""
                out.append(
                    (
                        f"{resource}/{version}",
                        alias,
                        node.get("configuration") or {},
                        raw,
                    )
                )
    return out


@lru_cache(maxsize=4)
def published_fields(kind: str) -> frozenset[str]:
    """Exactly what ``snapshot`` writes for one satisfied condition of ``kind``.

    Built from raw config through ``TriggerSpec.from_config`` — the path a deployed trigger
    takes — with a second condition because a compound trigger needs two.
    """
    tc = trigger_conditions()
    first = (
        {"id": "c", "kind": kind, "purposes": ["proxy/viewing"]}
        if kind == tc.ConditionKind.REPRESENTATION.value
        else {"id": "c", "kind": kind, "namespace": "ns"}
    )
    spec = tc.TriggerSpec.from_config(
        "t",
        {"conditions": [first, {"id": "d", "kind": "metadata", "namespace": "other"}]},
    )
    state = tc.TriggerState(
        tenant_id="t",
        pipeline_id="p",
        trigger_instance_id="t",
        asset_id="a",
        fingerprint="f",
        observed={
            "c": tc.Observation(id="x", version=1),
            "d": tc.Observation(id="o", version=1),
        },
    )
    return frozenset(tc.snapshot(spec, state)["conditions"]["c"])


def check(
    bodies: list[Body],
    *,
    normalise: Callable[[Any], Any],
    load_output_sources: dict[str, str],
) -> list[tuple[str, str]]:
    """Every durable-state finding as ``(where, message)``. Pure over its inputs."""
    findings: list[tuple[str, str]] = []
    all_writes = writes(bodies)
    all_reads = reads(bodies)

    # 1. every read names a key some shipped body writes
    failed: set[tuple[str, str]] = set()
    for who, namespace, key, field in all_reads:
        written = all_writes.get(namespace, set())
        if not written:
            failed.add((who, key))
            findings.append(
                (who, f"reads namespace {namespace!r}, which no shipped body writes")
            )
        elif field not in readable(written, normalise):
            failed.add((who, key))
            findings.append(
                (
                    who,
                    f"reads {key}={field!r} from {namespace!r}, but no shipped body writes that "
                    f"key in either spelling (written: {sorted(written)})",
                )
            )

    # 2. what ships NOW agrees: newest reads against newest writes
    latest = newest(bodies)
    latest_writes = writes(latest)
    for who, namespace, key, field in reads(latest):
        if (who, key) in failed:
            continue  # already reported by (1)
        if field in readable(latest_writes.get(namespace, set()), normalise):
            continue
        findings.append(
            (
                who,
                f"reads {key}={field!r} from {namespace!r}, which only a SUPERSEDED version "
                f"writes — no pipeline's newest version does "
                f"(newest writers write: {sorted(latest_writes.get(namespace, set()))})",
            )
        )

    # 3. the bridge the camelCase reads rely on
    for where, source in sorted(load_output_sources.items()):
        if "metaVersion" in source and "snake_to_camel_keys(" not in source:
            findings.append(
                (
                    where,
                    "does pinned (metaVersion) reads but dropped the snake->camel bridge",
                )
            )

    # 4-5. compound triggers wait on something real and publish what is read
    all_namespaces = written_namespaces(bodies)
    for who, alias, config, raw in compound_triggers(bodies):
        kinds: dict[str, str] = {}
        for cond in config.get("conditions") or []:
            kinds[str(cond.get("id"))] = str(cond.get("kind"))
            if (
                cond.get("kind") == "metadata"
                and not _is_import_variable(cond.get("namespace"))
                and cond.get("namespace") not in all_namespaces
            ):
                findings.append(
                    (
                        f"{who}:{alias}",
                        f"waits on namespace {cond.get('namespace')!r}, which no shipped body "
                        "writes at the asset grain — the trigger would never fire, and nothing "
                        "would say so",
                    )
                )
        for ref_alias, cid, field in TRIGGER_REF.findall(raw):
            if ref_alias != alias:
                continue
            if cid not in kinds:
                findings.append(
                    (
                        who,
                        f"reads conditions.{cid}.{field}, but {alias} declares no condition {cid!r}",
                    )
                )
                continue
            published = published_fields(kinds[cid])
            if field not in published and (
                who,
                f"{alias}.conditions.{cid}.{field}",
            ) not in (_known_unresolved()):
                findings.append(
                    (
                        who,
                        f"reads conditions.{cid}.{field}, but a {kinds[cid]} condition publishes "
                        f"only {sorted(published)}",
                    )
                )
    return findings


def gate_g16_durable_state(ctx: Context) -> GateResult:  # noqa: ARG001 — gate signature
    result = GateResult(
        "G16",
        "what one pipeline writes to durable asset state, another reads back",
    )
    bodies = shipped_bodies()
    result.checked = len(bodies)
    sources = {
        common.rel(p): p.read_text(encoding="utf-8")
        for p in sorted(_LOAD_OUTPUT.glob("*/src/handler.py"))
    }
    all_reads = reads(bodies)
    triggers = compound_triggers(bodies)
    # Non-vacuous: the seam this gate exists for must still be visible to it.
    if not all_reads:
        result.add(
            _RESOURCES,
            "found no load-output asset-metadata read — the scan has gone stale",
        )
    if not triggers:
        result.add(
            _RESOURCES, "found no asset-conditions-trigger — the scan has gone stale"
        )
    for where, message in check(
        bodies, normalise=snake_to_camel_keys(), load_output_sources=sources
    ):
        result.add(where, message)
    result.note = (
        f"{len(all_reads)} cross-pipeline metadata read(s) against "
        f"{sum(len(v) for v in writes(bodies).values())} written key(s); "
        f"{len(triggers)} compound trigger(s)"
    )
    return result
