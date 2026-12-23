"""Legacy single-``generatedBy`` view over :mod:`medialake_node_core.provenance`.

Writer nodes on the 2.x line (``update-asset-metadata`` ≤ 2.1, ``update-entity-metadata``
1.0) record ONE prompt/model block per value. The platform now records a LIST of
contributions; this module projects that list back onto the single block those
nodes expect: exactly one contribution → that block, several → ``None`` (never a
guess). New nodes use :func:`medialake_node_core.provenance.resolve_contributions`.
"""

from __future__ import annotations

from typing import Any

from medialake_node_core.provenance import (
    MAX_ENVELOPE_GENERATION,
    contribution_from_result,
    envelope_generation,
    normalize_contribution,
    output_generation,
    resolve_contributions,
)

__all__ = [
    "MAX_ENVELOPE_GENERATION",
    "attribution_from_invocation",
    "attribution_from_payload",
    "contribution_to_generated_by",
    "envelope_generation",
    "output_generation",
    "resolve_generated_by",
    "to_wire_generated_by",
]


def contribution_to_generated_by(contribution: dict[str, Any] | None) -> dict[str, Any] | None:
    """The legacy camelCase block for ONE contribution."""
    if not contribution:
        return None
    model = contribution.get("model") or {}
    prompt = contribution.get("prompt") or {}
    out: dict[str, Any] = {}
    if prompt.get("id"):
        out["promptId"] = prompt["id"]
        # A prompt version is a semver string; an int is a v2 record.
        version = prompt.get("version")
        if isinstance(version, int | str) and not isinstance(version, bool) and str(version).strip():
            out["promptVersion"] = str(version)
    if contribution.get("promptAlias"):
        out["promptAlias"] = contribution["promptAlias"]
    coordinate = model.get("coordinate") or ""
    if "/" in coordinate:
        provider_id, model_id = coordinate.split("/", 1)
        out["providerId"] = provider_id
        out["modelId"] = model_id
    elif model.get("id"):
        out["modelId"] = model["id"]
    for key in ("enforcementMode", "invocationId", "sourceStep", "sourceNodeRunId"):
        if contribution.get(key):
            out[key] = contribution[key]
    if isinstance(contribution.get("hops"), int):
        out["hops"] = contribution["hops"]
    return out if (out.get("promptId") or out.get("modelId")) else None


def to_wire_generated_by(block: Any) -> dict[str, Any] | None:
    """Normalise a legacy attribution block (either spelling) to camelCase."""
    if not isinstance(block, dict):
        return None
    if block.get("invocationId") and isinstance(block.get("model"), dict):
        return contribution_to_generated_by(normalize_contribution(block))
    keys = {
        "prompt_id": "promptId",
        "prompt_version": "promptVersion",
        "prompt_alias": "promptAlias",
        "provider_id": "providerId",
        "model_id": "modelId",
        "enforcement_mode": "enforcementMode",
        "invocation_id": "invocationId",
        "hops": "hops",
        "source_step": "sourceStep",
        "source_node_run_id": "sourceNodeRunId",
    }
    out: dict[str, Any] = {}
    for snake, camel in keys.items():
        value = block.get(camel, block.get(snake))
        if value is None or value == "" or isinstance(value, dict | list):
            continue
        if camel == "hops":
            try:
                out[camel] = int(value)
            except (TypeError, ValueError):
                continue
        else:
            out[camel] = str(value)
    if not (out.get("promptId") or out.get("modelId")):
        return None
    return out


def attribution_from_invocation(record: Any, *, hops: int = 0) -> dict[str, Any] | None:
    block = contribution_to_generated_by(normalize_contribution(record))
    if block is None:
        return None
    block.setdefault("hops", hops)
    return block


def attribution_from_payload(data: Any, *, hops: int = 1) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    explicit = to_wire_generated_by(data.get("generatedBy", data.get("generated_by")))
    if explicit is not None:
        carried = explicit.get("hops")
        explicit["hops"] = (carried + hops) if isinstance(carried, int) else hops
        return explicit
    generation = data.get("generation")
    if isinstance(generation, dict):
        block = contribution_to_generated_by(
            contribution_from_result(data, role=str(generation.get("role") or "generation"))
        )
        if block is not None:
            block["hops"] = hops
            return block

    # Pre-contribution nodes emitted these fields directly in their output.
    # Writer node versions on the 1.x/2.x lines still consume that immutable
    # contract, so the legacy adapter must continue to recognize it even though
    # new envelopes carry a `generation` list.
    prompt_id = data.get("prompt_id", data.get("promptId"))
    if not isinstance(prompt_id, str) or not prompt_id.strip():
        return None
    diagnostics = data.get("prompt_diagnostics", data.get("promptDiagnostics"))
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    provider = data.get("provider")
    provider = provider if isinstance(provider, dict) else {}
    return to_wire_generated_by(
        {
            "promptId": prompt_id.strip(),
            "promptVersion": diagnostics.get("promptVersion"),
            "promptAlias": data.get("prompt_alias") or diagnostics.get("promptAlias"),
            "enforcementMode": diagnostics.get("enforcementMode"),
            "invocationId": diagnostics.get("invocationId") or data.get("invocation_id"),
            "providerId": provider.get("id") or provider.get("providerId"),
            "modelId": provider.get("modelId") or provider.get("providerModelId"),
            "hops": hops,
        }
    )


def _same_legacy_producer(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two legacy blocks identify the same producer without guessing."""
    identity_keys = ("promptId", "promptVersion", "providerId", "modelId", "invocationId")
    return all(a.get(key) == b.get(key) for key in identity_keys if a.get(key)) and (
        a.get("promptId") == b.get("promptId") and a.get("modelId") == b.get("modelId")
    )


def resolve_generated_by(
    data: Any, *, inputs: Any = None, ctx: Any = None
) -> dict[str, Any] | None:
    """ONE block when exactly one contribution reaches the write, else ``None``."""
    contributions, truncated = resolve_contributions(data, inputs=inputs, ctx=ctx)
    if truncated or len(contributions) > 1:
        return None
    if len(contributions) == 1:
        return contribution_to_generated_by(contributions[0])

    # No new-style contribution reached the writer. Preserve the immutable
    # contract of old shipped node versions: source-path writes inspect their
    # primary input, fan-in writes attribute only when every legacy candidate
    # agrees, and old context records are the final fallback.
    block = attribution_from_payload(data, hops=1)
    if block is not None:
        return block

    primary = getattr(inputs, "data", None)
    if primary is not data:
        block = attribution_from_payload(primary, hops=1)
        if block is not None:
            return block

    fan_in = getattr(inputs, "inputs", None) or {}
    candidates: list[dict[str, Any]] = []
    for alias, upstream in fan_in.items() if isinstance(fan_in, dict) else ():
        found = attribution_from_payload(getattr(upstream, "data", None), hops=1)
        if found is None:
            continue
        found.setdefault("sourceStep", str(alias))
        candidates.append(found)
    if candidates:
        return (
            candidates[0]
            if all(_same_legacy_producer(candidates[0], c) for c in candidates[1:])
            else None
        )

    own = [
        found
        for found in (
            attribution_from_invocation(record, hops=0)
            for record in (getattr(ctx, "model_invocations", None) or [])
        )
        if found is not None
    ]
    if not own:
        return None
    return own[0] if all(_same_legacy_producer(own[0], record) for record in own[1:]) else None
