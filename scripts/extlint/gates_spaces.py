"""G29 — Spaces: every declared scope parses under the permission grammar.

A Space manifest lists the permissions it needs in ``scopes``. The manifest model checks
their shape; this gate checks them against the catalog with the permission-set validator
(``backend/src/permissions/domain/validation.py``), so a scope no permission set could hold
fails here and not at run time. It also holds ``extensions/spaces/first-party.yaml``, the
committed list of first-party ids, to its contract: a sorted list of unique, well-formed ids.
"""

from __future__ import annotations

from . import common
from .common import GateResult, load_json, load_yaml
from .gates_release import Context


def gate_g29_spaces(ctx: Context) -> GateResult:
    result = GateResult(
        "G29",
        "every Space scope parses under the permission grammar; first-party.yaml is well formed",
    )
    spaces = [a for a in ctx.artifacts if a.family == "space"]
    first_party = common.SPACES_FIRST_PARTY

    if spaces and not first_party.is_file():
        result.add(first_party, "missing; list the first-party Space ids")
    if first_party.is_file():
        result.checked += 1
        _check_first_party(first_party, result)

    if not spaces:
        return result
    validate = common.load_domain("permissions", "validation:validate_permission_string")[
        "validate_permission_string"
    ]
    for version in (v for a in spaces for v in a.versions):
        if not version.manifest.is_file():
            continue  # G1 reports it
        try:
            data = load_json(version.manifest)
        except Exception:  # noqa: BLE001 — G1 reports unreadable files
            continue
        scopes = data.get("scopes") if isinstance(data, dict) else None
        if not isinstance(scopes, list):
            continue
        result.checked += 1
        for scope in scopes:
            try:
                validate(scope)
            except Exception as exc:  # noqa: BLE001 — any rejection is the finding
                result.add(version.manifest, f"scope {scope!r} does not parse: {exc}")
    return result


def _check_first_party(path, result: GateResult) -> None:
    try:
        data = load_yaml(path)
    except Exception as exc:  # noqa: BLE001
        result.add(path, f"unreadable: {exc}")
        return
    ids = (
        data.get("first_party") if isinstance(data, dict) and set(data) == {"first_party"} else None
    )
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        result.add(path, "must be a mapping with one key, first_party, holding a list of ids")
        return
    pattern = common.space_manifest()["SPACE_ID_RE"]
    for i in ids:
        if not pattern.fullmatch(i):
            result.add(path, f"id {i!r} does not match the Space id pattern")
    if ids != sorted(set(ids)):
        result.add(path, "ids must be unique and sorted")
