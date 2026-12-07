"""G25 — sections and parameter rules; G26 — ports.

The strict model (G1) already refuses a malformed key: a condition outside the grammar, a
``decides_failure`` on a non-boolean, a ``section`` on a group child. What these gates add is
what one parameter cannot know about its siblings: that a condition names a parameter that
exists and a value it can hold, that a section is declared and used, that a derived value is
one of its options, that a port's ``fires_when`` leaves the node a port to fire.

Each rule is a pure function over one manifest, so the guardrail tests drive it with a
manifest that breaks exactly one rule.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from . import common
from .common import GateResult, load_json
from .gates_release import Context

#: Section titles the panel prints itself.
_RESERVED_SECTION_TITLES = frozenset({"required", "other options"})

#: Types whose value is one scalar: a condition may not read a sub-key of them.
_SCALAR_TYPES = frozenset(
    {
        "text",
        "textarea",
        "number",
        "slider",
        "boolean",
        "select",
        "multiselect",
        "color",
        "code",
        "file",
    }
)

#: What each ``model_capability`` key may bind, by the bound parameter's type.
_CAPABILITY_KEYS: dict[str, frozenset[str]] = {
    "families": frozenset({"select", "multiselect"}),
    "scopes": frozenset({"select", "multiselect"}),
    "segmentationMethods": frozenset({"select", "multiselect"}),
    "supportsFused": frozenset({"boolean"}),
    "fixedDimension": frozenset({"number"}),
}

PENDING_PORTS_FILE = Path(__file__).with_name("g26_pending_port_schemas.json")


def _conditions_module():
    common.ensure_shared_utilities_on_path()
    from shared_utilities import node_conditions  # noqa: PLC0415

    return node_conditions


def _leaves(raw: Any) -> Iterator[Mapping[str, Any]]:
    """Every ``{field, equals|in}`` leaf of a condition."""
    if not isinstance(raw, Mapping):
        return
    if "field" in raw:
        yield raw
        return
    for key in ("all", "any"):
        for child in raw.get(key) or []:
            yield from _leaves(child)
    if "not" in raw:
        yield from _leaves(raw["not"])


def _option_values(param: Mapping[str, Any]) -> list[Any] | None:
    options = param.get("options")
    if not isinstance(options, list):
        return None
    return [o.get("value") for o in options if isinstance(o, Mapping)]


def check_condition(
    where: str,
    raw: Any,
    siblings: Mapping[str, Mapping[str, Any]],
    *,
    derived_forbidden: bool = False,
) -> list[str]:
    """A condition parses, names siblings, and compares a select or boolean with a legal value."""
    nc = _conditions_module()
    try:
        nc.parse_condition(raw)
    except nc.ConditionError as exc:
        return [f"{where}: {exc}"]
    problems: list[str] = []
    for leaf in _leaves(raw):
        name, _, sub = str(leaf["field"]).partition(".")
        target = siblings.get(name)
        if target is None:
            problems.append(f"{where}: {name!r} is not a sibling parameter")
            continue
        kind = target.get("type")
        if sub:
            if kind in _SCALAR_TYPES:
                problems.append(f"{where}: {name!r} is a {kind}; it has no key {sub!r}")
            continue
        if derived_forbidden and target.get("derived") is not None:
            problems.append(f"{where}: reads derived {name!r}; a derived rule may not read another")
        values = leaf["in"] if "in" in leaf else [leaf.get("equals")]
        if kind == "boolean":
            bad = [v for v in values if not isinstance(v, bool)]
            if bad:
                problems.append(f"{where}: {name!r} is a boolean; {bad} can never match")
        elif kind == "select" and (legal := _option_values(target)) is not None:
            bad = [v for v in values if v not in legal]
            if bad:
                problems.append(f"{where}: {bad} not among {name!r}'s options {legal}")
    return problems


def _check_parameter(
    where: str,
    param: Mapping[str, Any],
    siblings: Mapping[str, Mapping[str, Any]],
    sections: set[str],
) -> list[str]:
    problems: list[str] = []
    required = param.get("required") is True
    section = param.get("section")
    if section is not None:
        if section not in sections:
            problems.append(f"{where}: section {section!r} is not declared in `sections`")
        if required:
            problems.append(
                f"{where}: a required parameter sits in Required, not in section {section!r}"
            )
    for key in ("required_when", "applies_when"):
        if param.get(key) is not None:
            problems.extend(check_condition(f"{where}.{key}", param[key], siblings))
    if param.get("visible_when") is not None and param.get("applies_when") is not None:
        problems.append(f"{where}: declare visible_when or applies_when, not both")
    if required and param.get("applies_when") is not None:
        problems.append(f"{where}: required with applies_when; use required_when")

    derived = param.get("derived")
    if derived is not None:
        problems.extend(_check_derived(where, param, derived, siblings))

    capability = param.get("model_capability")
    if isinstance(capability, Mapping):
        source = siblings.get(str(capability.get("field")))
        if source is None or source.get("type") != "model_reference":
            problems.append(
                f"{where}.model_capability: {capability.get('field')!r} is not a sibling model_reference"
            )
        key = capability.get("key")
        allowed = _CAPABILITY_KEYS.get(str(key))
        if allowed is None:
            problems.append(
                f"{where}.model_capability: unknown key {key!r}; one of {sorted(_CAPABILITY_KEYS)}"
            )
        elif param.get("type") not in allowed:
            problems.append(
                f"{where}.model_capability: {key!r} binds a {'/'.join(sorted(allowed))}, not a {param.get('type')}"
            )

    decides = param.get("decides_failure")
    if isinstance(decides, Mapping):
        true, false = decides.get("when_true"), decides.get("when_false")
        if not (
            isinstance(true, str) and true.strip() and isinstance(false, str) and false.strip()
        ):
            problems.append(f"{where}.decides_failure: both when_true and when_false are needed")
        elif " ".join(true.split()) == " ".join(false.split()):
            problems.append(f"{where}.decides_failure: when_true and when_false say the same thing")

    children = param.get("children") or []
    if children:
        scope = {c["name"]: c for c in children if isinstance(c, Mapping) and c.get("name")}
        for child in children:
            if isinstance(child, Mapping) and child.get("name"):
                problems.extend(
                    _check_parameter(f"{where}.children.{child['name']}", child, scope, sections)
                )
    return problems


def _check_derived(
    where: str,
    param: Mapping[str, Any],
    derived: Any,
    siblings: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    nc = _conditions_module()
    try:
        spec = nc.parse_derived(derived)
    except nc.ConditionError as exc:
        return [f"{where}.derived: {exc}"]
    problems: list[str] = []
    if "default" in param:
        problems.append(
            f"{where}.derived: a derived parameter has no default; `otherwise` is its fallback"
        )
    if param.get("required") is True or param.get("required_when") is not None:
        problems.append(
            f"{where}.derived: a derived parameter is never required; nobody chooses it"
        )
    if param.get("face") is True:
        problems.append(f"{where}.derived: a derived parameter is not shown on the node face")
    legal = _option_values(param)
    if legal is None:
        problems.append(f"{where}.derived: declare `options`, the values it can take")
    else:
        values = [r.value for r in spec.rules] + [spec.otherwise.value]
        bad = [v for v in values if v not in legal]
        if bad:
            problems.append(f"{where}.derived: values {bad} are not among the options {legal}")
    raw_rules = derived.get("rules") if isinstance(derived, Mapping) else []
    for i, rule in enumerate(raw_rules or []):
        problems.extend(
            check_condition(
                f"{where}.derived.rules.{i}.when",
                rule.get("when"),
                siblings,
                derived_forbidden=True,
            )
        )
    if spec.shown_under is not None and spec.shown_under not in siblings:
        problems.append(
            f"{where}.derived.shown_under: {spec.shown_under!r} is not a sibling parameter"
        )
    return problems


def check_rules(manifest: Mapping[str, Any]) -> list[str]:
    """G25 over one node version."""
    problems: list[str] = []
    params = [
        p for p in manifest.get("parameters") or [] if isinstance(p, Mapping) and p.get("name")
    ]
    top = {p["name"]: p for p in params}

    declared: list[str] = []
    for section in manifest.get("sections") or []:
        if not isinstance(section, Mapping):
            continue
        sid, title = section.get("id"), str(section.get("title", ""))
        if sid in declared:
            problems.append(f"sections.{sid}: declared twice")
        declared.append(sid)
        if " ".join(title.split()).casefold() in _RESERVED_SECTION_TITLES:
            problems.append(f"sections.{sid}: {title!r} is a title the panel prints itself")
        used = [p for p in params if p.get("section") == sid and p.get("required") is not True]
        if not used:
            problems.append(
                f"sections.{sid}: no optional or conditionally required parameter sits in it"
            )

    for p in params:
        problems.extend(_check_parameter(f"parameters.{p['name']}", p, top, set(declared)))
    return problems


def _is_data_port(port: Mapping[str, Any]) -> bool:
    kinds = set(port.get("kinds") or [])
    return not kinds & {"error", "trigger"}


def check_ports(manifest: Mapping[str, Any]) -> list[str]:
    """G26's ``fires_when`` rules over one node version."""
    nc = _conditions_module()
    problems: list[str] = []
    params = {
        p["name"]: p
        for p in manifest.get("parameters") or []
        if isinstance(p, Mapping) and p.get("name")
    }
    connections = manifest.get("connections") or {}
    for port in connections.get("inputs") or []:
        if isinstance(port, Mapping) and port.get("fires_when") is not None:
            problems.append(
                f"connections.inputs.{port.get('name')}: fires_when is for output ports"
            )
    outputs = [p for p in connections.get("outputs") or [] if isinstance(p, Mapping)]
    read_derived: set[str] = set()
    for port in outputs:
        rule = port.get("fires_when")
        if rule is None:
            continue
        where = f"connections.outputs.{port.get('name')}.fires_when"
        if not _is_data_port(port):
            problems.append(f"{where}: an error or trigger port fires on its own terms")
            continue
        problems.extend(check_condition(where, rule, params))
        for leaf in _leaves(rule):
            name = str(leaf.get("field", "")).partition(".")[0]
            if name in params and params[name].get("derived") is not None:
                read_derived.add(name)

    if problems or not read_derived:
        return problems
    defaults = {n: p["default"] for n, p in params.items() if "default" in p}
    data_ports = [p for p in outputs if _is_data_port(p)]
    for name in sorted(read_derived):
        spec = nc.parse_derived(params[name]["derived"])
        for value in [r.value for r in spec.rules] + [spec.otherwise.value]:
            if not any(nc.fires(p, {name: value}, defaults) for p in data_ports):
                problems.append(f"parameters.{name}: when it derives {value!r} no data port fires")
    return problems


def missing_schema_ports(manifest: Mapping[str, Any]) -> list[str]:
    """``node/port`` for each data output port that declares no ``output_schema``."""
    node_id = manifest.get("node_id")
    return [
        f"{node_id}/{p.get('name')}"
        for p in (manifest.get("connections") or {}).get("outputs") or []
        if isinstance(p, Mapping) and _is_data_port(p) and not p.get("output_schema")
    ]


def _newest_manifests(ctx: Context) -> Iterator[tuple[Path, dict]]:
    for artifact in ctx.artifacts:
        if artifact.family != "node" or not artifact.versions:
            continue
        newest = artifact.versions[-1]
        if not newest.manifest.is_file():
            continue
        try:
            data = load_json(newest.manifest)
        except ValueError:
            continue
        if isinstance(data, dict):
            yield newest.manifest, data


def gate_g25_sections(ctx: Context) -> GateResult:
    result = GateResult(
        "G25", "sections declared and used; conditions, derived and capability rules resolve"
    )
    for version in ctx.versions:
        if version.family != "node" or not version.manifest.is_file():
            continue
        try:
            data = load_json(version.manifest)
        except ValueError:
            continue  # G1 reports unreadable files
        if not isinstance(data, dict):
            continue
        result.checked += 1
        for problem in check_rules(data):
            result.add(version.manifest, problem)
    return result


def gate_g26_ports(ctx: Context) -> GateResult:
    result = GateResult("G26", "fires_when rules hold; newest data ports declare output_schema")
    for version in ctx.versions:
        if version.family != "node" or not version.manifest.is_file():
            continue
        try:
            data = load_json(version.manifest)
        except ValueError:
            continue
        if isinstance(data, dict):
            result.checked += 1
            for problem in check_ports(data):
                result.add(version.manifest, problem)

    pending = set(json.loads(PENDING_PORTS_FILE.read_text(encoding="utf-8"))["pending_ports"])
    missing: set[str] = set()
    for path, data in _newest_manifests(ctx):
        for port in missing_schema_ports(data):
            missing.add(port)
            if port not in pending:
                result.add(path, f"output port {port.split('/', 1)[1]!r} declares no output_schema")
    for stale in sorted(pending - missing):
        result.add(
            PENDING_PORTS_FILE,
            f"{stale} now declares output_schema or no longer exists; remove it (the list only shrinks)",
        )
    result.note = f"{len(pending & missing)} port(s) on the frozen output_schema backlog"
    return result
