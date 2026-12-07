"""Which authored text an extension version translates, and under which path.

One registry for the gate (G24), the drafting tool and the seeders, so the three agree on the
list. A path names keys and uses parameter, port, preset and option names, never list positions,
so reordering a manifest changes no key. The one indexed path is a derived rule's reason,
because rules have no name.

Nodes and blocks are registered; templates, agents, models and connectors join as each
family is filled. ``LOCALIZED_FAMILIES`` names the families whose every version must carry
a complete locale file (G24's presence rule): blocks from their MR, nodes from the bulk
docs release.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

#: The app's locales other than English (``frontend/src/i18n/locales/``). A new app locale adds
#: its code here and its files; nothing else changes.
MANIFEST_LOCALES: tuple[str, ...] = ("fr",)

#: Families whose every version translates every app locale, and whose README does too.
LOCALIZED_FAMILIES: frozenset[str] = frozenset({"block"})

#: The parameter keys a person reads.
_PARAMETER_TEXT = ("label", "help", "description", "placeholder", "not_applicable_reason")


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _parameter_paths(prefix: str, param: Mapping[str, Any], out: dict[str, str]) -> None:
    for key in _PARAMETER_TEXT:
        if text := _text(param.get(key)):
            out[f"{prefix}.{key}"] = text
    for option in param.get("options") or []:
        if isinstance(option, Mapping) and (text := _text(option.get("label"))):
            out[f"{prefix}.options.{option.get('value')}"] = text
    derived = param.get("derived")
    if isinstance(derived, Mapping):
        for i, rule in enumerate(derived.get("rules") or []):
            if isinstance(rule, Mapping) and (text := _text(rule.get("reason"))):
                out[f"{prefix}.derived.rules.{i}.reason"] = text
        otherwise = derived.get("otherwise")
        if isinstance(otherwise, Mapping) and (text := _text(otherwise.get("reason"))):
            out[f"{prefix}.derived.otherwise.reason"] = text
    decides = param.get("decides_failure")
    if isinstance(decides, Mapping):
        for key in ("when_true", "when_false"):
            if text := _text(decides.get(key)):
                out[f"{prefix}.decides_failure.{key}"] = text
    for child in param.get("children") or []:
        if isinstance(child, Mapping) and child.get("name"):
            _parameter_paths(f"{prefix}.children.{child['name']}", child, out)


def node_text_paths(
    manifest: Mapping[str, Any],
    presets: Iterable[Mapping[str, Any]] = (),
    release_notes: str | None = None,
) -> dict[str, str]:
    """Every translatable path a node version directory holds, with its English text."""
    out: dict[str, str] = {}
    for key in ("title", "summary", "description"):
        if text := _text(manifest.get(key)):
            out[key] = text
    for section in manifest.get("sections") or []:
        if isinstance(section, Mapping) and (text := _text(section.get("title"))):
            out[f"sections.{section.get('id')}.title"] = text
    for param in manifest.get("parameters") or []:
        if isinstance(param, Mapping) and param.get("name"):
            _parameter_paths(f"parameters.{param['name']}", param, out)
    connections = manifest.get("connections") or {}
    for side in ("inputs", "outputs"):
        for port in connections.get(side) or []:
            if not isinstance(port, Mapping) or not port.get("name"):
                continue
            prefix = f"connections.{side}.{port['name']}"
            for key in ("label", "description"):
                if text := _text(port.get(key)):
                    out[f"{prefix}.{key}"] = text
            for field in port.get("output_schema") or []:
                if isinstance(field, Mapping) and (text := _text(field.get("description"))):
                    out[f"{prefix}.output_schema.{field.get('path')}.description"] = text
    for preset in presets:
        preset_id = preset.get("preset_id")
        for key in ("name", "description"):
            if preset_id and (text := _text(preset.get(key))):
                out[f"presets.{preset_id}.{key}"] = text
    if text := _text(release_notes):
        out["release.notes"] = text
    return out


def block_text_paths(
    manifest: Mapping[str, Any], release_notes: str | None = None
) -> dict[str, str]:
    """Every translatable path of a block version: its name and description, each
    member's label by ``member_id``, each preset's name and description by ``preset_id``."""
    out: dict[str, str] = {}
    for key in ("name", "description"):
        if text := _text(manifest.get(key)):
            out[key] = text
    for member in manifest.get("members") or []:
        if (
            isinstance(member, Mapping)
            and member.get("member_id")
            and (text := _text(member.get("label")))
        ):
            out[f"members.{member['member_id']}.label"] = text
    for preset in manifest.get("presets") or []:
        if isinstance(preset, Mapping) and preset.get("preset_id"):
            for key in ("name", "description"):
                if text := _text(preset.get(key)):
                    out[f"presets.{preset['preset_id']}.{key}"] = text
    if text := _text(release_notes):
        out["release.notes"] = text
    return out


#: The paths whose text the panel prints on one line under the 90-character cap, in every
#: language (G24).
def is_capped_path(path: str) -> bool:
    last = path.rsplit(".", 1)[-1]
    return (
        path == "summary"
        or last in ("help", "not_applicable_reason", "when_true", "when_false")
        or (last == "reason" and ".derived." in path)
    )
