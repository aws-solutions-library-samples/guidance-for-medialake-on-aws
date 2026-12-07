"""Generation contributions — carried node to node, written as a LIST at the write.

WHY IT TRAVELS WITH THE PAYLOAD
-------------------------------
A metadata value is written by one node (``update-asset-metadata``,
``update-entity-metadata``) but the model calls that produced it often ran several
steps earlier, behind a wait, a transform or a join. The writer cannot ask the
run graph at write time — upstream NodeRun events are ingested asynchronously —
and walking the graph afterwards names every ANCESTOR that called a model, which
is not the same as the calls the value came from.

So the middleware carries the answer along the path the data actually took.
Every node-IO envelope (``output.json``) has a ``generation`` list of
**contributions** (``contracts/events/provenance.defs.schema.json``
``generationContribution``): one per model invocation whose output is in the
payload, each carrying the Models service's snapshot of what was called
(prompt id/version/slug/name, model id/coordinate/name) plus where in the run
the call happened (``hops``, ``sourceStep``, ``sourceNodeRunId``).

What a node's output carries is decided by its manifest ``lineage.outputPolicy``
(:func:`output_generation`):

* ``auto`` (default) — the node's own calls when it made any (its output IS
  what those calls produced), else every input's contributions one hop further;
* ``append`` — its own calls AND its inputs' (a node that enriches a prompt's
  output with a second prompt);
* ``pass_through`` — its inputs' only, even if it called a model (the call was
  incidental: a classifier that routes, not a producer);
* ``none`` — nothing; downstream values carry no generation from this path.

A node fed by several inputs carries the UNION: a join of two prompts' outputs
honestly carries both, and the writer records both (:func:`resolve_contributions`).
There is no "ambiguous → nothing" any more; fan-in is the contract. The list is
bounded (:data:`MAX_ENVELOPE_GENERATION`); an overflowing list is marked
truncated so a reader knows it is incomplete.

Where the chain breaks — a step that is not middleware-wrapped — the records
stop, and a value written downstream records no contribution. That is the safe
failure: absent, not wrong.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "ASSURANCE_ASSERTED",
    "MAX_ENVELOPE_GENERATION",
    "OUTPUT_POLICIES",
    "contribution_from_result",
    "contributions_from_payload",
    "envelope_generation",
    "normalize_contribution",
    "output_generation",
    "produced_by",
    "resolve_contributions",
]

#: Most contributions one envelope carries. A node downstream of more distinct
#: model calls than this is a join too wide to carry honestly; the reader is told.
MAX_ENVELOPE_GENERATION = 16

#: Envelope keys.
ENVELOPE_KEY = "generation"
ENVELOPE_TRUNCATED_KEY = "generation_truncated"

ASSURANCE_ASSERTED = "asserted"

#: Manifest ``lineage.outputPolicy`` values.
OUTPUT_POLICY_AUTO = "auto"
OUTPUT_POLICY_APPEND = "append"
OUTPUT_POLICY_PASS_THROUGH = "pass_through"
OUTPUT_POLICY_NONE = "none"
OUTPUT_POLICIES = frozenset(
    {OUTPUT_POLICY_AUTO, OUTPUT_POLICY_APPEND, OUTPUT_POLICY_PASS_THROUGH, OUTPUT_POLICY_NONE}
)

_SNAPSHOT_KEYS = ("kind", "id", "version", "coordinate", "nameAtWrite")


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _snapshot(raw: Any, *, kind: str) -> dict[str, Any] | None:
    """A ``resourceSnapshot`` with exactly the contract's keys, or ``None`` without an id."""
    if not isinstance(raw, dict):
        return None
    ident = raw.get("id")
    if not isinstance(ident, str) or not ident.strip():
        return None
    out: dict[str, Any] = {"kind": kind, "id": ident.strip(), "nameAtWrite": ""}
    name = raw.get("nameAtWrite")
    if isinstance(name, str):
        out["nameAtWrite"] = name
    version = raw.get("version")
    if isinstance(version, int) and not isinstance(version, bool):
        out["version"] = version
    elif isinstance(version, str) and version.strip():
        number = _as_int(version)
        out["version"] = number if number is not None else version.strip()
    coordinate = raw.get("coordinate")
    if isinstance(coordinate, str) and coordinate.strip():
        out["coordinate"] = coordinate.strip()
    return out


def normalize_contribution(raw: Any) -> dict[str, Any] | None:
    """A contract-shaped contribution from a stored/envelope record, or ``None``.

    Keeps only the contract's fields. A record without an ``invocationId`` and a
    ``model`` identifies no call and is dropped — the contract requires both.
    """
    if not isinstance(raw, dict):
        return None
    invocation_id = raw.get("invocationId") or raw.get("invocation_id")
    model = _snapshot(raw.get("model"), kind="model")
    if not isinstance(invocation_id, str) or not invocation_id.strip() or model is None:
        return None
    role = raw.get("role")
    out: dict[str, Any] = {
        "role": role.strip() if isinstance(role, str) and role.strip() else "generation",
        "invocationId": invocation_id.strip(),
        "model": model,
        "assurance": ASSURANCE_ASSERTED,
    }
    prompt = _snapshot(raw.get("prompt"), kind="prompt")
    if prompt is not None:
        out["prompt"] = prompt
    for key in ("enforcementMode", "invokedAt", "sourceStep", "sourceNodeRunId"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    hops = _as_int(raw.get("hops"))
    if hops is not None and hops >= 0:
        out["hops"] = hops
    attestation = raw.get("attestation")
    if isinstance(attestation, dict) and attestation.get("scheme") and attestation.get("signature"):
        out["attestation"] = dict(attestation)
        out["assurance"] = "attested" if raw.get("assurance") == "attested" else ASSURANCE_ASSERTED
    return out


def contribution_from_result(
    result: Any,
    *,
    role: str,
    prompt_id: str | None = None,
    prompt_alias: str | None = None,
) -> dict[str, Any] | None:
    """A contribution from a Models service invoke/embed/job result.

    Reads the service's ``generation`` snapshot (what was called, as it was at that
    moment). When a result predates the snapshot it falls back to
    ``provider.{id,modelId}`` + ``diagnostics.{promptVersion,enforcementMode,
    invocationId}`` with the ``prompt_id`` the node bound — identities only, no
    names, so a reader sees an empty ``nameAtWrite`` rather than a guess.
    """
    if not isinstance(result, dict):
        return None
    generation = result.get("generation")
    if isinstance(generation, dict):
        contribution = normalize_contribution({**generation, "role": role})
        if contribution is not None:
            if prompt_alias and "prompt" in contribution:
                contribution["promptAlias"] = str(prompt_alias)
            contribution["hops"] = 0
            return contribution

    provider = result.get("provider") if isinstance(result.get("provider"), dict) else {}
    diagnostics = result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else {}
    invocation_id = diagnostics.get("invocationId")
    provider_id = provider.get("id") or provider.get("providerId")
    model_id = provider.get("modelId") or provider.get("providerModelId")
    if not invocation_id or not model_id:
        return None
    raw: dict[str, Any] = {
        "role": role,
        "invocationId": invocation_id,
        "model": {
            "id": str(model_id),
            "coordinate": f"{provider_id}/{model_id}" if provider_id else str(model_id),
        },
        "enforcementMode": diagnostics.get("enforcementMode"),
        "hops": 0,
    }
    if prompt_id:
        raw["prompt"] = {"id": prompt_id, "version": diagnostics.get("promptVersion")}
    contribution = normalize_contribution(raw)
    if contribution is not None and prompt_alias and "prompt" in contribution:
        contribution["promptAlias"] = str(prompt_alias)
    return contribution


def contributions_from_payload(data: Any, *, hops: int = 1) -> list[dict[str, Any]]:
    """Contributions a payload carries explicitly, one hop further.

    Two shapes count: a ``generation`` LIST (an envelope's data copied into a
    payload) and a ``generation`` DICT (a raw Models response forwarded as the
    payload). Anything else is nothing — the middleware envelopes are the source
    of truth, this is only for producers it did not wrap.
    """
    if not isinstance(data, dict):
        return []
    raw = data.get(ENVELOPE_KEY)
    found: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        one = normalize_contribution({**raw, "role": raw.get("role") or "generation"})
        if one is not None:
            found.append(one)
    elif isinstance(raw, list):
        found.extend(c for c in (normalize_contribution(x) for x in raw) if c is not None)
    for contribution in found:
        contribution["hops"] = int(contribution.get("hops", 0)) + hops
    return found


# ---------------------------------------------------------------------------
# Envelope propagation (written by the middleware, read by writers)
# ---------------------------------------------------------------------------


def _key(contribution: dict[str, Any]) -> str:
    return contribution["invocationId"]


def _dedupe(contributions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for contribution in contributions:
        key = _key(contribution)
        if key in seen:
            continue
        seen.add(key)
        out.append(contribution)
    return out


def envelope_generation(envelope: Any) -> tuple[list[dict[str, Any]], bool]:
    """``(contributions, truncated)`` carried on a node-IO envelope."""
    if not isinstance(envelope, dict):
        return [], False
    raw = envelope.get(ENVELOPE_KEY)
    records = (
        [c for c in (normalize_contribution(x) for x in raw) if c is not None]
        if isinstance(raw, list)
        else []
    )
    return records, bool(envelope.get(ENVELOPE_TRUNCATED_KEY))


def _input_generations(inputs: Any):
    """Every input's ``(contributions, truncated)`` — the primary, then each fan-in edge."""
    primary = getattr(inputs, "generation", None)
    fan_in = getattr(inputs, "inputs", None) or {}
    if fan_in and isinstance(fan_in, dict):
        # The primary input is ALSO in the fan-in map; the map is the complete set.
        for upstream in fan_in.values():
            yield (
                list(getattr(upstream, "generation", None) or []),
                bool(getattr(upstream, "generation_truncated", False)),
            )
    elif primary:
        yield list(primary), bool(getattr(inputs, "generation_truncated", False))


def _inherited(inputs: Any) -> tuple[list[dict[str, Any]], bool]:
    """Every input's contributions, one hop further, de-duplicated by call."""
    records: list[dict[str, Any]] = []
    truncated = False
    for records_in, truncated_in in _input_generations(inputs):
        truncated = truncated or truncated_in
        for raw in records_in:
            contribution = normalize_contribution(raw)
            if contribution is None:
                continue
            contribution["hops"] = int(contribution.get("hops", 0)) + 1
            records.append(contribution)
    return _dedupe(records), truncated


def _own(
    model_invocations: list[dict[str, Any]] | None,
    *,
    step_name: str | None,
    node_run_id: str | None,
) -> list[dict[str, Any]]:
    own: list[dict[str, Any]] = []
    for raw in model_invocations or []:
        contribution = normalize_contribution(raw)
        if contribution is None:
            continue
        contribution["hops"] = 0
        if step_name:
            contribution["sourceStep"] = step_name
        if node_run_id:
            contribution["sourceNodeRunId"] = node_run_id
        own.append(contribution)
    return _dedupe(own)


def output_generation(
    *,
    model_invocations: list[dict[str, Any]] | None,
    inputs: Any,
    step_name: str | None,
    node_run_id: str | None,
    policy: str = OUTPUT_POLICY_AUTO,
) -> tuple[list[dict[str, Any]], bool]:
    """The ``generation`` a node's output envelope carries, under ``policy``.

    See the module docstring for the four policies. An unknown policy is treated
    as ``auto`` rather than refused: the manifest validator is where a bad value
    is reported, and a bad value must not stop a run.
    """
    policy = policy if policy in OUTPUT_POLICIES else OUTPUT_POLICY_AUTO
    if policy == OUTPUT_POLICY_NONE:
        return [], False
    own = _own(model_invocations, step_name=step_name, node_run_id=node_run_id)
    if policy == OUTPUT_POLICY_PASS_THROUGH or (policy == OUTPUT_POLICY_AUTO and not own):
        records, truncated = _inherited(inputs)
    elif policy == OUTPUT_POLICY_APPEND:
        inherited, truncated = _inherited(inputs)
        records = _dedupe(own + inherited)
    else:  # auto with own calls, or an unknown policy
        records, truncated = own, False
    if len(records) > MAX_ENVELOPE_GENERATION:
        return records[:MAX_ENVELOPE_GENERATION], True
    return records, truncated


def resolve_contributions(
    data: Any,
    *,
    inputs: Any = None,
    ctx: Any = None,
) -> tuple[list[dict[str, Any]], bool]:
    """``(contributions, truncated)`` to record for a value written from ``data``.

    The union of: every input envelope's contributions (one hop further), any the
    payload carries explicitly, and the writer's own calls (hop 0). De-duplicated
    by invocation. Never a guess — a value fed by two prompts records two
    contributions, and a chain the middleware did not wrap records none.
    """
    records, truncated = _inherited(inputs)
    records.extend(contributions_from_payload(data, hops=1))
    primary = getattr(inputs, "data", None)
    if primary is not None and primary is not data:
        records.extend(contributions_from_payload(primary, hops=1))
    fan_in = getattr(inputs, "inputs", None) or {}
    for alias, upstream in fan_in.items() if isinstance(fan_in, dict) else ():
        for contribution in contributions_from_payload(getattr(upstream, "data", None), hops=1):
            contribution.setdefault("sourceStep", str(alias))
            records.append(contribution)
    records.extend(
        _own(
            getattr(ctx, "model_invocations", None),
            step_name=getattr(ctx, "step_name", None) or None,
            node_run_id=getattr(ctx, "node_run_id", None) or None,
        )
    )
    records = _dedupe(records)
    if len(records) > MAX_ENVELOPE_GENERATION:
        return records[:MAX_ENVELOPE_GENERATION], True
    return records, truncated


def produced_by(ctx: Any, inputs: Any = None, data: Any = None) -> dict[str, Any]:
    """The ``producedBy`` body a creating node sends an owner (entities, relationships).

    ``{"runId": <this node run>, "contributions": [...]}`` — the run the owner
    verifies, and every contribution that reached this node (see
    :func:`resolve_contributions`). Omits ``contributions`` when there are none,
    so an unattributed create carries the run alone.
    """
    out: dict[str, Any] = {}
    run_id = getattr(ctx, "node_run_id", None)
    if run_id:
        out["runId"] = str(run_id)
    contributions, _truncated = resolve_contributions(
        data if data is not None else getattr(inputs, "data", None), inputs=inputs, ctx=ctx
    )
    if contributions:
        out["contributions"] = contributions
    return out
