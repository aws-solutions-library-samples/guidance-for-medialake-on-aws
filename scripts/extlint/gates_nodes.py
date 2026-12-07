"""G4 — node parameters: closed type enum, unique names, derived schema mirrors them.

Most of G4 holds by construction once a manifest parses under
``NodeVersionDefinition`` (G1): the type enum is closed and duplicate names are
refused by the model. What this gate adds is the *absence* of the three legacy
declarations and a positive check that the generated schema covers exactly the
declared parameters — the guard against a generator regression.
"""

from __future__ import annotations

from . import common
from .common import GateResult, load_json
from .gates_release import Context

LEGACY_KEYS = ("fields", "config_schema", "default_values")


def gate_g4_parameters(ctx: Context) -> GateResult:
    result = GateResult(
        "G4", "node parameters declared once; generated config_schema mirrors them"
    )
    model = common.nodes_models()["NodeVersionDefinition"]
    for version in ctx.versions:
        if version.family != "node" or not version.manifest.is_file():
            continue
        result.checked += 1
        try:
            data = load_json(version.manifest)
        except ValueError:
            continue  # G1 reports unreadable files
        legacy = [k for k in LEGACY_KEYS if k in data]
        if legacy:
            result.add(
                version.manifest,
                f"legacy configuration key(s) {legacy}; declare `parameters` only",
            )
            continue
        try:
            definition = model.model_validate(data)
        except Exception:  # noqa: BLE001 — G1 reports the parse error
            continue
        declared = {p.name for p in definition.parameters}
        generated = set(definition.config_schema.get("properties", {}))
        if declared != generated:
            result.add(
                version.manifest,
                f"generated config_schema properties {sorted(generated)} != parameters {sorted(declared)}",
            )
    return result
