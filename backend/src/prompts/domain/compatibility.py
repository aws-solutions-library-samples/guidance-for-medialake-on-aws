"""Signature and minimum-bump computation for prompt versions.

A prompt's **signature** is the part of its content a caller depends on: its
variables (name, type, required, purpose, count, constraints), what it produces,
its prompt type, its output schema and its segmentation definitions with their
fields. Everything else — body text, descriptions, guidance, settings, the
recommended model — is wording or advice and never breaks a caller.

:func:`compute_bump` diffs two signatures and names the smallest bump that honours
semver: **major** when the prompt asks more of its callers or promises less to
them, **minor** when it asks less or promises more, **patch** when only wording
changed. Each finding is a plain-language :class:`Change` the publish dialog shows.

Pure Python, no AWS imports.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from domain.models import Definition, PromptContent, PromptType, Variable
from domain.versions import Bump, max_bump

__all__ = ["Change", "CompatibilityResult", "compute_bump", "signature", "signature_digest"]


@dataclass
class Change:
    """One signature difference, with the bump it forces and why."""

    bump: Bump
    message: str
    field: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"bump": self.bump, "message": self.message, "field": self.field}


@dataclass
class CompatibilityResult:
    bump: Bump
    changes: list[Change] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"bump": self.bump, "changes": [c.to_dict() for c in self.changes]}


# ---------------------------------------------------------------------------
# Signature
# ---------------------------------------------------------------------------


def _variable_signature(var: Variable) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": var.type.value,
        "required": var.required and var.default is None,
        "allowed_values": var.allowed_values,
        "min": var.min,
        "max": var.max,
        "max_length": var.max_length,
    }
    if var.is_media:
        assert var.purpose is not None and var.count is not None
        out["purpose"] = var.purpose.value
        out["count"] = {"min": var.count.min, "max": var.count.max}
    return out


def _schema_fields(schema: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Top-level fields of an object schema: ``name → {type, required, enum}``."""
    if not isinstance(schema, dict):
        return {}
    props = schema.get("properties")
    if not isinstance(props, dict):
        return {}
    required = set(schema.get("required") or [])
    out: dict[str, dict[str, Any]] = {}
    for name, spec in props.items():
        spec = spec if isinstance(spec, dict) else {}
        out[str(name)] = {
            "type": spec.get("type"),
            "required": name in required,
            "enum": sorted(map(str, spec["enum"])) if isinstance(spec.get("enum"), list) else None,
        }
    return out


def _definition_signature(definition: Definition) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if definition.schema_binding is not None:
        for name in definition.field_guidance:
            spec = definition.fields.get(name, {}) if isinstance(definition.fields, dict) else {}
            fields[name] = {
                "type": spec.get("type"),
                "enum": sorted(map(str, spec["enum"]))
                if isinstance(spec.get("enum"), list)
                else None,
            }
        binding: dict[str, Any] | None = {
            "namespace": definition.schema_binding.namespace,
            "major": definition.schema_binding.major,
        }
    else:
        for name, spec in definition.fields.items():
            spec = spec if isinstance(spec, dict) else {}
            fields[name] = {
                "type": spec.get("type", "string"),
                "enum": sorted(map(str, spec["enum"]))
                if isinstance(spec.get("enum"), list)
                else None,
            }
        binding = None
    coverage = getattr(definition.coverage, "value", definition.coverage)
    return {"coverage": coverage, "fields": fields, "binding": binding}


def signature(content: PromptContent) -> dict[str, Any]:
    """The caller-facing contract of ``content``."""
    sig: dict[str, Any] = {
        "prompt_type": content.prompt_type.value,
        "variables": {v.name: _variable_signature(v) for v in content.variables},
    }
    if content.prompt_type == PromptType.STANDARD:
        sig["produces"] = content.produces.value
        if content.output is not None:
            sig["output"] = {
                "strict": content.output.strict,
                "schema_ref": (
                    content.output.schema_ref.model_dump() if content.output.schema_ref else None
                ),
                "fields": _schema_fields(content.output.json_schema),
            }
    else:
        sig["time_source"] = content.time_source.value
        sig["segment_duration"] = (
            content.segment_duration.model_dump() if content.segment_duration else None
        )
        sig["definitions"] = {d.id: _definition_signature(d) for d in content.definitions}
    return sig


def signature_digest(content: PromptContent) -> str:
    """SHA-256 over the canonical signature."""
    canonical = json.dumps(signature(content), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Bump computation
# ---------------------------------------------------------------------------


def compute_bump(previous: PromptContent | None, draft: PromptContent) -> CompatibilityResult:
    """The minimum bump from ``previous`` to ``draft`` with every reason.

    ``previous`` is ``None`` for a first publish; the result is then ``major`` with
    no changes, which yields ``1.0.0``.
    """
    if previous is None:
        return CompatibilityResult("major", [])
    changes: list[Change] = []
    old, new = signature(previous), signature(draft)

    if old["prompt_type"] != new["prompt_type"]:
        changes.append(
            Change(
                "major", f"Changes the prompt type to {new['prompt_type']}: breaking", "promptType"
            )
        )
    _diff_variables(old["variables"], new["variables"], changes)

    if draft.prompt_type == PromptType.STANDARD and previous.prompt_type == PromptType.STANDARD:
        if old.get("produces") != new.get("produces"):
            changes.append(
                Change("major", f"Changes produces to {new['produces']}: breaking", "produces")
            )
        _diff_output(old.get("output"), new.get("output"), changes)
    elif draft.prompt_type == PromptType.SEGMENTATION and previous.prompt_type == draft.prompt_type:
        if old.get("time_source") != new.get("time_source"):
            changes.append(
                Change("minor", f"Changes the time source to {new['time_source']}", "timeSource")
            )
        _diff_segment_duration(old.get("segment_duration"), new.get("segment_duration"), changes)
        _diff_definitions(old.get("definitions", {}), new.get("definitions", {}), changes)

    if not changes:
        _diff_advice(previous, draft, changes)

    return CompatibilityResult(
        max_bump(*(c.bump for c in changes)) if changes else "patch", changes
    )


def _diff_variables(old: dict[str, Any], new: dict[str, Any], changes: list[Change]) -> None:
    for name in sorted(set(old) - set(new)):
        kind = "required" if old[name]["required"] else "optional"
        changes.append(
            Change("major", f"Removes {kind} variable `{name}`: breaking", f"variables.{name}")
        )
    for name in sorted(set(new) - set(old)):
        if new[name]["required"]:
            changes.append(
                Change("major", f"Adds required variable `{name}`: breaking", f"variables.{name}")
            )
        else:
            changes.append(Change("minor", f"Adds optional variable `{name}`", f"variables.{name}"))
    for name in sorted(set(old) & set(new)):
        o, n = old[name], new[name]
        where = f"variables.{name}"
        if o["type"] != n["type"]:
            changes.append(
                Change("major", f"Changes the type of `{name}` to {n['type']}: breaking", where)
            )
            continue
        if o.get("purpose") != n.get("purpose"):
            changes.append(
                Change(
                    "major",
                    f"Changes the purpose of `{name}` to {n.get('purpose')}: breaking",
                    where,
                )
            )
        if not o["required"] and n["required"]:
            changes.append(Change("major", f"Makes `{name}` required: breaking", where))
        elif o["required"] and not n["required"]:
            changes.append(Change("minor", f"Makes `{name}` optional", where))
        _diff_constraint(o["allowed_values"], n["allowed_values"], name, where, changes)
        _diff_bound(o["min"], n["min"], name, where, "min", lower=True, changes=changes)
        _diff_bound(o["max"], n["max"], name, where, "max", lower=False, changes=changes)
        _diff_bound(
            o["max_length"], n["max_length"], name, where, "maxLength", lower=False, changes=changes
        )
        if "count" in o and "count" in n:
            oc, nc = o["count"], n["count"]
            if nc["min"] > oc["min"]:
                changes.append(
                    Change(
                        "major",
                        f"Raises the minimum count of `{name}` to {nc['min']}: breaking",
                        where,
                    )
                )
            elif nc["min"] < oc["min"]:
                changes.append(Change("minor", f"Lowers the minimum count of `{name}`", where))
            if nc["max"] < oc["max"]:
                changes.append(
                    Change(
                        "major",
                        f"Lowers the maximum count of `{name}` to {nc['max']}: breaking",
                        where,
                    )
                )
            elif nc["max"] > oc["max"]:
                changes.append(Change("minor", f"Raises the maximum count of `{name}`", where))


def _diff_constraint(
    old: list | None, new: list | None, name: str, where: str, changes: list[Change]
) -> None:
    if old == new:
        return
    if new is None:
        changes.append(Change("minor", f"Removes the allowed values of `{name}`", where))
    elif old is None or not set(map(str, old)) <= set(map(str, new)):
        changes.append(Change("major", f"Narrows the allowed values of `{name}`: breaking", where))
    else:
        changes.append(Change("minor", f"Widens the allowed values of `{name}`", where))


def _diff_bound(
    old: Any, new: Any, name: str, where: str, label: str, *, lower: bool, changes: list[Change]
) -> None:
    """``lower`` says the bound is a minimum (raising narrows) rather than a maximum."""
    if old == new:
        return
    if new is None:
        changes.append(Change("minor", f"Removes the {label} of `{name}`", where))
        return
    narrows = old is None or (new > old if lower else new < old)
    if narrows:
        changes.append(
            Change("major", f"Narrows the {label} of `{name}` to {new}: breaking", where)
        )
    else:
        changes.append(Change("minor", f"Widens the {label} of `{name}`", where))


def _diff_output(old: dict | None, new: dict | None, changes: list[Change]) -> None:
    if old is None and new is None:
        return
    if old is None:
        changes.append(Change("minor", "Adds an output schema", "output"))
        return
    if new is None:
        changes.append(Change("major", "Removes the output schema: breaking", "output"))
        return
    if not old["strict"] and new["strict"]:
        changes.append(Change("major", "Turns strict output on: breaking", "output.strict"))
    elif old["strict"] and not new["strict"]:
        changes.append(Change("minor", "Turns strict output off", "output.strict"))
    if old["schema_ref"] != new["schema_ref"]:
        if (
            (old["schema_ref"] or {}).get("block_id") == (new["schema_ref"] or {}).get("block_id")
            and old["schema_ref"]
            and new["schema_ref"]
        ):
            changes.append(
                Change(
                    "major",
                    f"Moves the output block to major {new['schema_ref']['major']}: breaking",
                    "output.schema",
                )
            )
        else:
            changes.append(Change("major", "Changes the output block: breaking", "output.schema"))
    _diff_fields(
        old["fields"], new["fields"], "output field", "output.schema", changes, track_required=True
    )


def _diff_fields(
    old: dict[str, Any],
    new: dict[str, Any],
    noun: str,
    where: str,
    changes: list[Change],
    *,
    track_required: bool,
) -> None:
    for name in sorted(set(old) - set(new)):
        changes.append(Change("major", f"Removes {noun} `{name}`: breaking", f"{where}.{name}"))
    for name in sorted(set(new) - set(old)):
        changes.append(Change("minor", f"Adds {noun} `{name}`", f"{where}.{name}"))
    for name in sorted(set(old) & set(new)):
        o, n = old[name], new[name]
        here = f"{where}.{name}"
        if o.get("type") != n.get("type"):
            changes.append(
                Change(
                    "major",
                    f"Changes the type of {noun} `{name}` to {n.get('type')}: breaking",
                    here,
                )
            )
        if track_required:
            if o.get("required") and not n.get("required"):
                changes.append(Change("major", f"Makes {noun} `{name}` optional: breaking", here))
            elif not o.get("required") and n.get("required"):
                changes.append(Change("minor", f"Makes {noun} `{name}` required", here))
        oe, ne = o.get("enum"), n.get("enum")
        if oe != ne:
            if oe is None:
                changes.append(
                    Change("major", f"Adds a value list to {noun} `{name}`: breaking", here)
                )
            elif ne is None:
                changes.append(Change("minor", f"Removes the value list of {noun} `{name}`", here))
            else:
                added = sorted(set(ne) - set(oe))
                removed = sorted(set(oe) - set(ne))
                if added:
                    changes.append(
                        Change("major", f"Adds value(s) {added} to {noun} `{name}`: breaking", here)
                    )
                if removed:
                    changes.append(
                        Change("minor", f"Removes value(s) {removed} from {noun} `{name}`", here)
                    )


def _diff_segment_duration(old: dict | None, new: dict | None, changes: list[Change]) -> None:
    if old == new:
        return
    o_min, o_max = (old or {}).get("min"), (old or {}).get("max")
    n_min, n_max = (new or {}).get("min"), (new or {}).get("max")
    narrows = (n_min is not None and (o_min is None or n_min > o_min)) or (
        n_max is not None and (o_max is None or n_max < o_max)
    )
    if narrows:
        changes.append(Change("major", "Narrows the segment duration: breaking", "segmentDuration"))
    else:
        changes.append(Change("minor", "Widens the segment duration", "segmentDuration"))


def _diff_definitions(old: dict[str, Any], new: dict[str, Any], changes: list[Change]) -> None:
    for name in sorted(set(old) - set(new)):
        changes.append(
            Change("major", f"Removes definition `{name}`: breaking", f"definitions.{name}")
        )
    for name in sorted(set(new) - set(old)):
        changes.append(Change("minor", f"Adds definition `{name}`", f"definitions.{name}"))
    for name in sorted(set(old) & set(new)):
        o, n = old[name], new[name]
        where = f"definitions.{name}"
        if o["coverage"] != n["coverage"]:
            changes.append(
                Change(
                    "major", f"Changes the coverage of `{name}` to {n['coverage']}: breaking", where
                )
            )
        if o["binding"] != n["binding"]:
            changes.append(
                Change("major", f"Changes the schema block of `{name}`: breaking", where)
            )
        _diff_fields(
            o["fields"],
            n["fields"],
            f"field of `{name}`",
            f"{where}.fields",
            changes,
            track_required=False,
        )


def _diff_advice(previous: PromptContent, draft: PromptContent, changes: list[Change]) -> None:
    """Settings, defaults and the recommended model: minor, never breaking."""
    old_defaults = {v.name: v.default for v in previous.variables}
    new_defaults = {v.name: v.default for v in draft.variables}
    if old_defaults != new_defaults:
        changes.append(Change("minor", "Changes a variable default", "variables"))
    old_rec = previous.recommended.model_dump(mode="json") if previous.recommended else None
    new_rec = draft.recommended.model_dump(mode="json") if draft.recommended else None
    if old_rec != new_rec:
        changes.append(Change("minor", "Changes the recommended model or settings", "recommended"))
    if previous.cache != draft.cache:
        changes.append(Change("minor", f"Sets caching to {draft.cache.value}", "cache"))
