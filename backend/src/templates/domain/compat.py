"""Breaking-change detection between two versions of one resource. Pure Python.

A consumer's declared range (``^1.0.0``) is its promise about which versions work for it,
and the shared-resource resolver (:mod:`domain.resolution`) upgrades shared resources on
the strength of that promise. The promise is only as good as the author's semver, so
publish holds every non-major release to it: :func:`breaking_changes` compares a new
version with its predecessor in the same major, and :func:`assert_semver_honest` refuses
the publish with ``TEMPLATE-035`` when anything breaks.

**Only the public contract is compared.** What other resources and packages actually
depend on, per kind:

* **schema** — identity (namespace, scope, plane), the field set by ``fieldId`` (removed or
  renamed), key and granularity policy, and a relationship's endpoints and cardinality.
* **prompt** — category, modality, its input slots and template variables, and the output
  contract (a JSON Schema readers depend on).
* **pipeline** — activation, products, invocation inputs and invocation outputs.
  The node graph, node versions, prompts, retries and labels are implementation.
* **agent** — the skills and tools assigned to it and the model provider.
* **entity-view** — the entity type it is the page for, and its scope.
* **skill** — its name, tool bindings and required scopes.
* **node** — its parameters and its output connections.

Everything is **derived from the body**, never declared, so the contract cannot drift
from what the resource does. An author who knows a derived surface is not really public
can waive one change by its stable :attr:`BreakingChange.code`, with a reason
(``spec.compatibility_waivers``).

"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from domain.errors import NonMajorBreakingChangeError
from domain.semver import Version

__all__ = [
    "BreakingChange",
    "assert_semver_honest",
    "breaking_changes",
    "comparison_base",
    "PipelineContract",
    "pipeline_contract",
    "same_compatibility_line",
]


@dataclass(frozen=True, order=True)
class BreakingChange:
    """One change a consumer of the old version could observe.

    ``code`` is stable and is what a waiver names, e.g.
    ``pipeline.products.removed:metadata:speech.diarization``.
    """

    code: str
    detail: str

    def to_api_response(self) -> dict[str, str]:
        return {"code": self.code, "detail": self.detail}


# ---------------------------------------------------------------------------
# Which release a new version is judged against
# ---------------------------------------------------------------------------


def same_compatibility_line(a: Version, b: Version) -> bool:
    """Whether ``a`` and ``b`` are inside one caret range of each other.

    Majors for ``>=1``; for ``0.x`` the minor is the compatibility line, which is what
    ``^0.2.3`` means (``>=0.2.3 <0.3.0``).
    """
    if a.major != b.major:
        return False
    return a.major > 0 or a.minor == b.minor


def comparison_base(version: str, published: Iterable[str]) -> str | None:
    """The highest published version below ``version`` on the same compatibility line.

    ``None`` for the first release of a line — a new major is allowed to break anything.
    """
    target = Version.parse(version)
    best: Version | None = None
    for text in published:
        try:
            candidate = Version.parse(str(text))
        except Exception:  # noqa: BLE001 — a damaged row must not block a publish
            continue
        if candidate >= target or not same_compatibility_line(candidate, target):
            continue
        if best is None or candidate > best:
            best = candidate
    return str(best) if best is not None else None


def assert_semver_honest(
    *,
    kind: str,
    ref: str,
    version: str,
    base_version: str | None,
    old_body: Any,
    new_body: Any,
    declared_breaking: bool = False,
    waivers: Iterable[str] = (),
) -> list[BreakingChange]:
    """Refuse a non-major release that breaks its predecessor (``TEMPLATE-035``).

    Also refuses a release that **declares** itself breaking (``breaking: true`` in
    ``release.yaml``) without being the first of a new line: the declaration and the
    version number are two statements of one fact, and they must agree.

    Returns the waived changes, so the caller can record them on the release.
    """
    if base_version is None:
        return []
    if declared_breaking:
        raise NonMajorBreakingChangeError(
            f"{ref} {version} declares `breaking: true` but is on the same compatibility "
            f"line as {base_version}; a breaking release must be a new major",
            changes=[],
        )
    waived = set(waivers)
    changes = breaking_changes(kind, old_body, new_body)
    blocking = [c for c in changes if c.code not in waived]
    if blocking:
        raise NonMajorBreakingChangeError(
            f"{ref} {version} breaks consumers of {base_version} without a major version: "
            + "; ".join(c.detail for c in blocking)
            + ". Publish it as a new major, restore the contract, or waive a change that "
            "is provably not public in `spec.compatibility_waivers`",
            changes=[c.to_api_response() for c in blocking],
        )
    return [c for c in changes if c.code in waived]


def breaking_changes(kind: str, old_body: Any, new_body: Any) -> list[BreakingChange]:
    """Every breaking change from ``old_body`` to ``new_body``, sorted by code.

    Raises:
        ValueError: for a kind with no checker. Closed for the same reason the sharing
            table is: an unchecked kind would let any change through as a minor.
    """
    try:
        checker = _CHECKERS[str(kind)]
    except KeyError:
        raise ValueError(f"no compatibility checker for resource kind {kind!r}") from None
    return sorted(set(checker(_doc(old_body), _doc(new_body))))


# ---------------------------------------------------------------------------
# Shared diff helpers
# ---------------------------------------------------------------------------


def _doc(body: Any) -> dict[str, Any]:
    return body if isinstance(body, dict) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple, set, frozenset)) else []


def _strs(value: Any) -> set[str]:
    return {str(v) for v in _list(value)}


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _not_fixed(value: Any) -> bool:
    """A value the release does not fix: computed at run time (``{{nodes...}}``) or
    supplied by the installer (``${var}``). A ``{{ref:...}}`` IS fixed — it names a
    sibling resource of the same release."""
    if not isinstance(value, str):
        return False
    if "${" in value:
        return True
    return "{{" in value and "{{ref:" not in value.replace(" ", "")


def _removed(surface: str, what: str, old: set[str], new: set[str]) -> list[BreakingChange]:
    return [
        BreakingChange(f"{surface}.removed:{item}", f"{what} {item!r} was removed")
        for item in sorted(old - new)
    ]


def _changed(surface: str, what: str, old: Any, new: Any) -> list[BreakingChange]:
    if _canon(old) == _canon(new):
        return []
    return [BreakingChange(f"{surface}.changed", f"{what} changed from {old!r} to {new!r}")]


def _selector(surface: str, what: str, old: Any, new: Any) -> list[BreakingChange]:
    """A list that selects what something applies to, where EMPTY means ALL.

    Narrowing breaks (an item removed, or all → some); widening does not.
    """
    old_s, new_s = _strs(old), _strs(new)
    if not new_s:
        return []
    if not old_s:
        return [
            BreakingChange(
                f"{surface}.narrowed",
                f"{what} narrowed from any to {sorted(new_s)}",
            )
        ]
    return _removed(surface, what, old_s, new_s)


def _inputs(surface: str, what: str, old: Any, new: Any) -> list[BreakingChange]:
    """Named inputs a caller supplies: removed, retyped, or newly required breaks."""

    def by_name(items: Any) -> dict[str, dict[str, Any]]:
        return {
            str(i.get("name")): i for i in _list(items) if isinstance(i, dict) and i.get("name")
        }

    old_by, new_by = by_name(old), by_name(new)
    out = _removed(surface, what, set(old_by), set(new_by))
    for name, field in sorted(new_by.items()):
        prior = old_by.get(name)
        required = bool(field.get("required"))
        if prior is None:
            if required:
                out.append(
                    BreakingChange(
                        f"{surface}.required_added:{name}", f"required {what} {name!r} was added"
                    )
                )
            continue
        if prior.get("type") != field.get("type"):
            out.append(
                BreakingChange(
                    f"{surface}.retyped:{name}",
                    f"{what} {name!r} type changed from {prior.get('type')!r} "
                    f"to {field.get('type')!r}",
                )
            )
        if required and not prior.get("required"):
            out.append(
                BreakingChange(f"{surface}.now_required:{name}", f"{what} {name!r} became required")
            )
    return out


def _output_schema(surface: str, old: Any, new: Any, path: str = "$") -> list[BreakingChange]:
    """A JSON Schema that readers depend on: what a reader could rely on must stay.

    Breaking: a property removed, a property no longer required, a type changed, new
    enum values (a reader's exhaustive handling breaks). Adding properties or
    requirements only promises more.
    """
    old, new = _doc(old), _doc(new)
    if not old:
        return []
    out: list[BreakingChange] = []
    if "type" in old and _canon(old.get("type")) != _canon(new.get("type")):
        out.append(
            BreakingChange(
                f"{surface}.retyped:{path}",
                f"output {path} type changed from {old.get('type')!r} to {new.get('type')!r}",
            )
        )
        return out
    if "enum" in old:
        added = _strs(new.get("enum")) - _strs(old.get("enum"))
        if added or "enum" not in new:
            out.append(
                BreakingChange(
                    f"{surface}.enum_widened:{path}",
                    f"output {path} may now hold values outside {sorted(_strs(old.get('enum')))}",
                )
            )
    old_props, new_props = _doc(old.get("properties")), _doc(new.get("properties"))
    for name in sorted(old_props):
        child = f"{path}.{name}"
        if name not in new_props:
            out.append(BreakingChange(f"{surface}.removed:{child}", f"output {child} was removed"))
            continue
        out.extend(_output_schema(surface, old_props[name], new_props[name], child))
    for name in sorted(_strs(old.get("required")) - _strs(new.get("required"))):
        if name in new_props:
            out.append(
                BreakingChange(
                    f"{surface}.optional:{path}.{name}",
                    f"output {path}.{name} is no longer always present",
                )
            )
    if "items" in old:
        out.extend(_output_schema(surface, old.get("items"), new.get("items"), f"{path}[]"))
    return out


# ---------------------------------------------------------------------------
# Per-kind checkers
# ---------------------------------------------------------------------------


def _schema(old: dict[str, Any], new: dict[str, Any]) -> list[BreakingChange]:
    out: list[BreakingChange] = []
    for key in ("namespace", "scope", "plane"):
        out += _changed(f"schema.{key}", f"schema {key}", old.get(key), new.get(key))

    def fields(doc: dict[str, Any]) -> dict[str, str]:
        return {
            str(f["fieldId"]): str(f.get("name", ""))
            for f in _list(doc.get("fields"))
            if isinstance(f, dict) and f.get("fieldId")
        }

    old_f, new_f = fields(old), fields(new)
    for field_id in sorted(set(old_f) - set(new_f)):
        out.append(
            BreakingChange(
                f"schema.fields.removed:{field_id}", f"field {old_f[field_id]!r} was removed"
            )
        )
    for field_id in sorted(set(old_f) & set(new_f)):
        if old_f[field_id] != new_f[field_id]:
            out.append(
                BreakingChange(
                    f"schema.fields.renamed:{field_id}",
                    f"field {old_f[field_id]!r} was renamed to {new_f[field_id]!r}",
                )
            )
    for key in ("keyPolicy", "granularityPolicy"):
        if key in old:
            out += _changed(f"schema.{key}", key, old.get(key), new.get(key))

    old_rel, new_rel = _doc(old.get("relationship")), _doc(new.get("relationship"))
    if old_rel:
        for end in ("sourceTypes", "targetTypes"):
            out += _removed(
                f"schema.relationship.{end}",
                f"relationship {end[:-5]} type",
                _strs(old_rel.get(end)),
                _strs(new_rel.get(end)),
            )
        out += _changed(
            "schema.relationship.cardinality",
            "relationship cardinality",
            old_rel.get("cardinality"),
            new_rel.get("cardinality"),
        )
    return out


def _prompt(old: dict[str, Any], new: dict[str, Any]) -> list[BreakingChange]:
    o, n = _doc(old.get("draft", old)), _doc(new.get("draft", new))
    out = _changed("prompt.category", "prompt category", o.get("category"), n.get("category"))
    o_io, n_io = _doc(o.get("modalityIo")), _doc(n.get("modalityIo"))
    # A caller must supply every input modality and a reader handles every output one.
    out += [
        BreakingChange(f"prompt.modality.input_added:{m}", f"input modality {m!r} is now required")
        for m in sorted(_strs(n_io.get("input")) - _strs(o_io.get("input")))
    ]
    out += _changed(
        "prompt.modality.output", "output modality", o_io.get("output"), n_io.get("output")
    )
    out += _inputs("prompt.slots", "slot", o.get("slots"), n.get("slots"))
    out += _inputs(
        "prompt.templateVariables",
        "template variable",
        o.get("templateVariables"),
        n.get("templateVariables"),
    )
    o_out, n_out = _doc(o.get("outputContract")), _doc(n.get("outputContract"))
    if "jsonSchema" in n_out or "schemaRef" not in n_out:
        out += _output_schema("prompt.output", o_out.get("jsonSchema"), n_out.get("jsonSchema"))
    # else: the contract moved to a referenced schema, which is held to its own semver
    # by this same gate; an inline schema and a reference cannot be compared here.
    if "schemaRef" in o_out and "schemaRef" in n_out:
        out += _changed(
            "prompt.output.schemaRef", "output schema", o_out["schemaRef"], n_out["schemaRef"]
        )
    return out


def _agent(old: dict[str, Any], new: dict[str, Any]) -> list[BreakingChange]:
    def skills(doc: dict[str, Any]) -> set[str]:
        return {
            str(s.get("skill_id") or s.get("skillId") or s.get("name"))
            if isinstance(s, dict)
            else str(s)
            for s in _list(doc.get("skill_assignments"))
        }

    out = _removed("agent.skills", "assigned skill", skills(old), skills(new))
    out += _removed(
        "agent.tools", "tool", _strs(old.get("direct_tool_ids")), _strs(new.get("direct_tool_ids"))
    )

    def provider(model: Any) -> str | None:
        if not isinstance(model, str) or not model or "${" in model:
            return None  # supplied by the installer, so not part of the release
        return model.split(".", 1)[0] if "." in model else model

    if provider(old.get("model_id")) and provider(old.get("model_id")) != provider(
        new.get("model_id")
    ):
        out += _changed(
            "agent.model_provider",
            "model provider",
            provider(old.get("model_id")),
            provider(new.get("model_id")),
        )
    return out


def _entity_view(old: dict[str, Any], new: dict[str, Any]) -> list[BreakingChange]:
    return _changed(
        "entity_view.entityTypeId", "entity type", old.get("entityTypeId"), new.get("entityTypeId")
    ) + _changed("entity_view.scope", "view scope", old.get("scope"), new.get("scope"))


def _skill(old: dict[str, Any], new: dict[str, Any]) -> list[BreakingChange]:
    def tools(doc: dict[str, Any]) -> set[str]:
        return {
            str(t.get("tool") or t.get("name") or _canon(t)) if isinstance(t, dict) else str(t)
            for t in _list(doc.get("toolBindings"))
        }

    out = _changed("skill.name", "skill name", old.get("name"), new.get("name"))
    out += _removed("skill.tools", "tool binding", tools(old), tools(new))
    out += [
        BreakingChange(
            f"skill.scopes.added:{s}", f"required scope {s!r} was added (re-authorizes the skill)"
        )
        for s in sorted(_strs(new.get("requiredScopes")) - _strs(old.get("requiredScopes")))
    ]
    return out


def _node(old: dict[str, Any], new: dict[str, Any]) -> list[BreakingChange]:
    def outputs(doc: dict[str, Any]) -> set[str]:
        return {
            str(o.get("name"))
            for o in _list(_doc(doc.get("connections")).get("outputs"))
            if isinstance(o, dict)
        }

    return _inputs("node.parameters", "parameter", old.get("parameters"), new.get("parameters")) + (
        _removed("node.outputs", "output connection", outputs(old), outputs(new))
    )


# ---------------------------------------------------------------------------
# Pipelines — the four-surface public contract
# ---------------------------------------------------------------------------

#: Per trigger type: (selector keys where empty means all, scalar keys that must not
#: change, input-form key). Unlisted trigger types are compared by presence alone.
_TRIGGERS: Mapping[str, tuple[tuple[str, ...], tuple[str, ...], str | None]] = {
    "connector-ingest-trigger": (("asset_types", "asset_sub_types", "connectors"), (), None),
    "manual-trigger": (("accepts",), (), "trigger_form"),
    "representation-registered-trigger": (("representation_types",), (), None),
    "service-event-trigger": (("event_types",), ("service",), None),
    "pipeline-event-trigger": ((), ("event_type", "source_pipeline_id"), None),
    "batch-settled-trigger": (("batch_kinds", "source_pipelines", "states"), (), None),
    "agent-trigger": (("allowedTeams", "allowedUsers"), (), None),
    "asset-conditions-trigger": ((), (), None),
    # The namespace and the re-run policy are the contract; predicates and watched
    # fields narrow or widen what starts it and are compared by presence (like
    # asset-conditions' conditions) rather than as selectors.
    "metadata-trigger": ((), ("namespace", "rerun"), None),
}


@dataclass(frozen=True)
class _Trigger:
    selectors: Mapping[str, frozenset[str]]
    scalars: Mapping[str, str]
    #: ``service-event-trigger`` detail filter: key -> allowed values (empty = any).
    filters: Mapping[str, frozenset[str]]
    #: ``asset-conditions-trigger``: every condition, canonicalized.
    conditions: frozenset[str]
    form: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class PipelineContract:
    activation: Mapping[str, _Trigger]
    products: frozenset[str]
    invokable: bool
    inputs: tuple[dict[str, Any], ...]
    outputs: frozenset[str]


def _is_trigger(node: dict[str, Any]) -> bool:
    return node.get("category") == "trigger" or str(node.get("nodeType", "")).endswith("-trigger")


def pipeline_contract(body: Any) -> PipelineContract:
    """Derive a pipeline's public contract from its body."""
    doc = _doc(body)
    nodes = [n for n in _list(doc.get("nodes")) if isinstance(n, dict)]

    activation: dict[str, _Trigger] = {}
    for node in nodes:
        if not _is_trigger(node):
            continue
        ntype = str(node.get("nodeType"))
        cfg = _doc(node.get("configuration"))
        selector_keys, scalar_keys, form_key = _TRIGGERS.get(ntype, ((), (), None))
        prior = activation.get(ntype)
        selectors: dict[str, frozenset[str]] = {}
        for key in selector_keys:
            values = frozenset(_strs(cfg.get(key)))
            if prior is not None:
                # Two triggers of one type: the union of what they accept; empty is all.
                earlier = prior.selectors.get(key, frozenset())
                values = frozenset() if not values or not earlier else values | earlier
            selectors[key] = values
        activation[ntype] = _Trigger(
            selectors=selectors,
            scalars={k: _canon(cfg.get(k)) for k in scalar_keys},
            filters={
                str(k): frozenset(_strs(v)) for k, v in _doc(cfg.get("detail_filter")).items()
            },
            conditions=frozenset(_canon(c) for c in _list(cfg.get("conditions"))),
            form=tuple(f for f in _list(cfg.get(form_key)) if isinstance(f, dict))
            if form_key
            else (),
        )

    products: set[str] = set()
    for node in nodes:
        products |= _products(str(node.get("nodeType")), _doc(node.get("configuration")))

    # Invocation outputs: `invoke-pipeline` returns the child's result untyped, so a body
    # has no output surface to derive yet. A body that declares `outputs` (named, like a
    # trigger form) is diffed; until the pipelines service types child results, none do.
    # Inferring outputs from terminal node types was tried against the shipped library
    # and flagged internal refactors, not contract changes.
    outputs = frozenset(
        str(o.get("name")) for o in _list(doc.get("outputs")) if isinstance(o, dict)
    )
    manual = activation.get("manual-trigger")
    return PipelineContract(
        activation=activation,
        products=frozenset(products),
        invokable=manual is not None,
        inputs=manual.form if manual else (),
        outputs=outputs,
    )


def _products(ntype: str, cfg: Mapping[str, Any]) -> set[str]:
    """What one node writes that other resources read, as ``{kind}:{identity}``."""
    out: set[str] = set()

    def add(kind: str, value: Any) -> None:
        if isinstance(value, str) and value and not _not_fixed(value):
            out.add(f"{kind}:{value}")

    if ntype == "update-asset-metadata":
        # Node 1.x nests the target under updateAsset/updateRepresentation; 2.x states
        # it at the top level with a `grain`. Both spellings name the same product.
        grain = cfg.get("grain")
        add("representation" if grain == "representation" else "metadata", cfg.get("namespace"))
        add("representation", cfg.get("purpose"))
        add("segments", cfg.get("segmentsNamespace"))
        add("metadata", _doc(cfg.get("updateAsset")).get("namespace"))
        add("representation", _doc(cfg.get("updateRepresentation")).get("purpose"))
    elif ntype == "representation-register":
        for purpose in _list(cfg.get("outputPurposes")):
            add("representation", purpose)
    elif ntype in {"create-entity", "materialize-entity-graph"}:
        for key, value in _walk(cfg):
            if key == "entityTypeId":
                add("entity", value)
            elif key == "relationshipType":
                add("relationship", value)
    elif ntype == "store-embeddings":
        for route in _list(cfg.get("routes")):
            add("embeddings", _doc(route).get("routeAlias"))
        add("embeddings", cfg.get("indexId"))
    elif ntype == "voice-index-write":
        out.add("voice-index:speaker")
    return out


def _walk(value: Any) -> Iterable[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield str(key), child
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _pipeline(old: dict[str, Any], new: dict[str, Any]) -> list[BreakingChange]:
    o, n = pipeline_contract(old), pipeline_contract(new)
    out: list[BreakingChange] = []

    # Activation: what starts it.
    for ntype in sorted(o.activation):
        if ntype not in n.activation:
            out.append(
                BreakingChange(
                    f"pipeline.activation.removed:{ntype}", f"trigger {ntype!r} was removed"
                )
            )
            continue
        ot, nt = o.activation[ntype], n.activation[ntype]
        for key in sorted(ot.selectors):
            out += _selector(
                f"pipeline.activation.{ntype}.{key}",
                f"{ntype} {key}",
                ot.selectors[key],
                nt.selectors.get(key),
            )
        for key in sorted(ot.scalars):
            out += _changed(
                f"pipeline.activation.{ntype}.{key}",
                f"{ntype} {key}",
                ot.scalars[key],
                nt.scalars.get(key),
            )
        for key in sorted(set(nt.filters) - set(ot.filters)):
            if nt.filters[key]:
                out.append(
                    BreakingChange(
                        f"pipeline.activation.{ntype}.filter_added:{key}",
                        f"{ntype} now filters on {key}",
                    )
                )
        for key in sorted(set(ot.filters) & set(nt.filters)):
            out += _selector(
                f"pipeline.activation.{ntype}.filter.{key}",
                f"{ntype} filter {key}",
                ot.filters[key],
                nt.filters[key],
            )
        for cond in sorted(nt.conditions - ot.conditions):
            out.append(
                BreakingChange(
                    f"pipeline.activation.{ntype}.condition_added:{cond}",
                    f"{ntype} gained a condition, so it now runs for fewer assets: {cond}",
                )
            )

    # Products: what it writes that others read.
    out += _removed("pipeline.products", "product", set(o.products), set(n.products))

    # Invocation inputs and outputs, for a pipeline something can invoke.
    if o.invokable:
        if not n.invokable:
            out.append(
                BreakingChange(
                    "pipeline.invocation.removed", "the pipeline can no longer be invoked"
                )
            )
        else:
            out += _inputs("pipeline.inputs", "invocation input", o.inputs, n.inputs)
            out += _removed("pipeline.outputs", "invocation output", set(o.outputs), set(n.outputs))
    return out


_CHECKERS: Mapping[str, Callable[[dict[str, Any], dict[str, Any]], Sequence[BreakingChange]]] = {
    "schema": _schema,
    "prompt": _prompt,
    "pipeline": _pipeline,
    "agent": _agent,
    "entity-view": _entity_view,
    "skill": _skill,
    "node": _node,
}
