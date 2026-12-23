"""The provenance contract in Python — ``contracts/events/provenance.defs.schema.json``.

One stamp per artefact version. This module is the only place that knows the
wire shape; owners call :func:`stamp` and :func:`contribution`, projectors call
:func:`normalize_stamp`, and nobody hand-builds the dict.

Why plain dicts and not a model class: the stamp is stored as-is in DynamoDB,
emitted as-is on events and returned as-is by the APIs. A class in each service
would be a third copy of the schema; the contract fixture test in
``contracts/tests`` is the schema check, and :func:`normalize_stamp` is the
read-side tolerance (open content, unknown ``attestation.scheme`` → asserted).

Attestation is NOT implemented here. What IS implemented is the canonical byte
form a future signer and verifier agree on (:func:`canonical_attestation_bytes`,
RFC 8785 for the payload's flat shape), tested against the frozen golden in
``contracts/provenance/fixtures``.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Final

CONTRACT_VERSION: Final = 1

ORIGIN_PIPELINE: Final = "pipeline"
ORIGIN_USER: Final = "user"
ORIGIN_CONNECTOR: Final = "connector"
ORIGIN_MODEL: Final = "model"
ORIGIN_SYSTEM: Final = "system"
ORIGIN_AGENT: Final = "agent"
ORIGINS: Final = frozenset(
    {ORIGIN_PIPELINE, ORIGIN_USER, ORIGIN_CONNECTOR, ORIGIN_MODEL, ORIGIN_SYSTEM, ORIGIN_AGENT}
)

#: Characters of a free-text prompt kept on a stamp (contract ``inlinePrompt.text``).
#: The id hashes the FULL text, so two prompts that share a 4096-character prefix
#: still have different ids; ``length``/``truncated`` say what was cut.
INLINE_PROMPT_MAX_CHARS: Final = 4096
#: Serialized size cap of a contribution's ``parameters`` (contract: 4 KiB).
PARAMETERS_MAX_BYTES: Final = 4096
#: Parameter keys that are never recorded (matched case-insensitively, as a
#: substring of the key): credentials and anything that grants access.
_SECRET_KEY_RE: Final = re.compile(
    r"(secret|token|password|passwd|credential|api[_-]?key|authorization|auth|signature|cookie|session)",
    re.IGNORECASE,
)
#: Parameter keys that are the prompt itself (recorded as ``inlinePrompt``, not here).
_PROMPT_KEYS: Final = frozenset({"prompt", "text", "inputtext", "input_text"})
#: Values that are never recorded: presigned/credentialed URLs and inline media.
_SECRET_VALUE_RE: Final = re.compile(
    r"(x-amz-(signature|credential|security-token)|[?&](sig|signature|token|key)=|^data:)",
    re.IGNORECASE,
)

ASSURANCE_ASSERTED: Final = "asserted"
ASSURANCE_ATTESTED: Final = "attested"

#: Exactly the ``attestationPayload`` fields, in contract order (the canonical
#: form sorts them anyway; the list is what ``attestation_payload`` is allowed to
#: carry — nothing else is ever signed).
ATTESTATION_FIELDS: Final = (
    "tenantId",
    "invocationId",
    "promptId",
    "promptVersion",
    "providerId",
    "providerModelId",
    "executionId",
    "nodeRunId",
    "invokedAt",
)
_ATTESTATION_REQUIRED: Final = (
    "tenantId",
    "invocationId",
    "providerId",
    "providerModelId",
    "invokedAt",
)


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def ref(kind: str, id: str) -> dict[str, str]:
    """``ResourceRef``."""
    if not kind or not id:
        raise ValueError("a resource ref needs both kind and id")
    return {"kind": kind, "id": id}


def snapshot(
    kind: str,
    id: str,
    *,
    name: str,
    version: int | str | None = None,
    coordinate: str | None = None,
) -> dict[str, Any]:
    """``ResourceSnapshot`` — identity plus the display name AS IT IS NOW.

    ``name`` may be empty when the owner has none; it may never be omitted,
    because an absent name on a stamp is indistinguishable from a lookup that
    was skipped.
    """
    out: dict[str, Any] = {"kind": kind, "id": id, "nameAtWrite": name or ""}
    if version is not None:
        out["version"] = version
    if coordinate:
        out["coordinate"] = coordinate
    return out


def artifact(
    kind: str, id: str, *, version: int | None = None, namespace: str | None = None
) -> dict[str, Any]:
    """``ArtifactRef``."""
    out: dict[str, Any] = {"kind": kind, "id": id}
    if version is not None:
        out["version"] = int(version)
    if namespace:
        out["namespace"] = namespace
    return out


# ---------------------------------------------------------------------------
# Stamp parts
# ---------------------------------------------------------------------------


def inline_prompt(text: str) -> dict[str, Any] | None:
    """``InlinePrompt`` — a free-text prompt no Prompt Service prompt owns.

    ``id`` is ``sha256:`` of the FULL text (UTF-8), so identical prompts converge
    on one identity; the stored text is capped at :data:`INLINE_PROMPT_MAX_CHARS`.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    out: dict[str, Any] = {
        "id": "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "text": text[:INLINE_PROMPT_MAX_CHARS],
        "length": len(text),
    }
    if len(text) > INLINE_PROMPT_MAX_CHARS:
        out["truncated"] = True
    return out


def _scalar_ok(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, float)):
        return True
    return isinstance(value, str) and not _SECRET_VALUE_RE.search(value)


def sanitize_parameters(raw: Any) -> dict[str, Any] | None:
    """The generation parameters worth recording, with nothing that grants access.

    Keeps scalar values and arrays of scalars; drops nested objects (inline media,
    provider envelopes), keys that name a credential, the prompt itself (it is
    ``inlinePrompt``), and values that are presigned/credentialed URLs or ``data:``
    URIs. Stops adding keys at :data:`PARAMETERS_MAX_BYTES` serialized, in key
    order, so the record is bounded and deterministic.
    """
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key in sorted(raw):
        if not isinstance(key, str) or not key.strip():
            continue
        if _SECRET_KEY_RE.search(key) or key.lower() in _PROMPT_KEYS:
            continue
        value = raw[key]
        if isinstance(value, list):
            if not all(_scalar_ok(v) and not isinstance(v, list) for v in value):
                continue
        elif not _scalar_ok(value):
            continue
        candidate = {**out, key: value}
        if (
            len(json.dumps(candidate, separators=(",", ":"), ensure_ascii=False).encode())
            > PARAMETERS_MAX_BYTES
        ):
            continue
        out = candidate
    return out or None


def agent_run(
    *,
    invocation_id: str,
    agent: dict[str, Any],
    session_id: str | None = None,
    kind: str | None = None,
    tool: str | None = None,
    principal: dict[str, str] | None = None,
) -> dict[str, Any]:
    """``AgentRun`` — the verified agent run that performed the write."""
    out: dict[str, Any] = {"invocationId": invocation_id, "agent": agent}
    if session_id:
        out["sessionId"] = session_id
    if kind in ("interactive", "task"):
        out["kind"] = kind
    if tool:
        out["tool"] = tool
    if principal:
        out["principal"] = principal
    return out


def writer_run(
    *,
    execution_id: str,
    node_run_id: str,
    pipeline: dict[str, Any],
    node: dict[str, Any],
    node_instance_id: str | None = None,
    manifest_digest: str | None = None,
    is_test: bool | None = None,
    is_draft: bool | None = None,
) -> dict[str, Any]:
    """``WriterRun`` — the verified pipeline run that performed the write."""
    out: dict[str, Any] = {
        "executionId": execution_id,
        "nodeRunId": node_run_id,
        "pipeline": pipeline,
        "node": node,
    }
    if node_instance_id:
        out["nodeInstanceId"] = node_instance_id
    if manifest_digest:
        out["manifestDigest"] = manifest_digest
    if is_test is not None:
        out["isTest"] = bool(is_test)
    if is_draft is not None:
        out["isDraft"] = bool(is_draft)
    return out


def contribution(
    *,
    role: str,
    invocation_id: str,
    model: dict[str, Any],
    prompt: dict[str, Any] | None = None,
    enforcement_mode: str | None = None,
    source_node_run_id: str | None = None,
    hops: int | None = None,
    invoked_at: str | None = None,
    attestation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``GenerationContribution`` — one model invocation that is in the value.

    ``assurance`` is derived, never passed: ``attested`` only when an attestation
    is attached (and the caller has verified it), ``asserted`` otherwise.
    """
    if not role or not invocation_id:
        raise ValueError("a contribution needs a role and an invocation id")
    out: dict[str, Any] = {
        "role": role,
        "invocationId": invocation_id,
        "model": model,
        "assurance": ASSURANCE_ATTESTED if attestation else ASSURANCE_ASSERTED,
    }
    if prompt:
        out["prompt"] = prompt
    if enforcement_mode:
        out["enforcementMode"] = enforcement_mode
    if source_node_run_id:
        out["sourceNodeRunId"] = source_node_run_id
    if hops is not None:
        out["hops"] = int(hops)
    if invoked_at:
        out["invokedAt"] = invoked_at
    if attestation:
        out["attestation"] = dict(attestation)
    return out


def stamp(
    *,
    origin: str,
    actor: dict[str, str],
    written_at: str,
    writer_run: dict[str, Any] | None = None,
    contributions: list[dict[str, Any]] | None = None,
    derived_from: list[dict[str, Any]] | None = None,
    producer_label: str | None = None,
    agent_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``Provenance`` stamp.

    Enforces the contract's conditional rules here as well as in the schema: a
    ``pipeline`` origin must carry its ``writerRun``, an ``agent`` origin its
    ``agentRun``.
    """
    if origin not in ORIGINS:
        raise ValueError(f"unknown provenance origin {origin!r}")
    if origin == ORIGIN_PIPELINE and not writer_run:
        raise ValueError("a pipeline-origin stamp must carry writerRun")
    if origin == ORIGIN_AGENT and not agent_run:
        raise ValueError("an agent-origin stamp must carry agentRun")
    out: dict[str, Any] = {
        "contractVersion": CONTRACT_VERSION,
        "origin": origin,
        "actor": actor,
        "contributions": list(contributions or []),
        "derivedFrom": list(derived_from or []),
        "writtenAt": written_at,
    }
    if writer_run:
        out["writerRun"] = writer_run
    if agent_run:
        out["agentRun"] = agent_run
    if producer_label:
        out["producerLabel"] = producer_label
    return out


# ---------------------------------------------------------------------------
# Read side
# ---------------------------------------------------------------------------


def normalize_stamp(raw: Any) -> dict[str, Any] | None:
    """A stamp as a reader should treat it, or ``None`` when ``raw`` is not one.

    Open content: unknown fields are kept. The one semantic adjustment is that a
    contribution whose ``attestation`` is absent or malformed reads as
    ``asserted`` — a verifier that does not know the scheme must not upgrade it.
    """
    if not isinstance(raw, dict) or not raw.get("origin") or not isinstance(raw.get("actor"), dict):
        return None
    out = dict(raw)
    contributions: list[dict[str, Any]] = []
    for item in raw.get("contributions") or []:
        if not isinstance(item, dict) or not item.get("invocationId"):
            continue
        entry = dict(item)
        attestation = entry.get("attestation")
        if not (
            isinstance(attestation, dict)
            and attestation.get("scheme")
            and attestation.get("signature")
        ):
            entry.pop("attestation", None)
            entry["assurance"] = ASSURANCE_ASSERTED
        elif entry.get("assurance") not in (ASSURANCE_ASSERTED, ASSURANCE_ATTESTED):
            entry["assurance"] = ASSURANCE_ASSERTED
        contributions.append(entry)
    out["contributions"] = contributions
    out["derivedFrom"] = [
        d for d in (raw.get("derivedFrom") or []) if isinstance(d, dict) and d.get("id")
    ]
    return out


def prompt_ids_of(stamp_: dict[str, Any] | None) -> list[str]:
    """Distinct prompt ids across the contributions, in contribution order."""
    seen: list[str] = []
    for c in (stamp_ or {}).get("contributions") or []:
        pid = ((c.get("prompt") or {}).get("id")) if isinstance(c, dict) else None
        if pid and pid not in seen:
            seen.append(pid)
    return seen


def model_ids_of(stamp_: dict[str, Any] | None) -> list[str]:
    """Distinct model coordinates (``provider/model``) across the contributions."""
    seen: list[str] = []
    for c in (stamp_ or {}).get("contributions") or []:
        model = c.get("model") if isinstance(c, dict) else None
        key = (model or {}).get("coordinate") or (model or {}).get("id")
        if key and key not in seen:
            seen.append(key)
    return seen


# ---------------------------------------------------------------------------
# Attestation canonical form (frozen; no signing here)
# ---------------------------------------------------------------------------


def attestation_payload(
    *,
    tenant_id: str,
    invocation_id: str,
    provider_id: str,
    provider_model_id: str,
    invoked_at: str,
    prompt_id: str | None = None,
    prompt_version: str | int | None = None,
    execution_id: str | None = None,
    node_run_id: str | None = None,
) -> dict[str, Any]:
    """The ``attestationPayload`` — optional fields OMITTED, never ``null``."""
    out: dict[str, Any] = {
        "tenantId": tenant_id,
        "invocationId": invocation_id,
        "providerId": provider_id,
        "providerModelId": provider_model_id,
        "invokedAt": invoked_at,
    }
    if prompt_id:
        out["promptId"] = prompt_id
    if prompt_version is not None:
        # A semantic version string (prompts v3); a legacy integer is kept as its text.
        out["promptVersion"] = str(prompt_version)
    if execution_id:
        out["executionId"] = execution_id
    if node_run_id:
        out["nodeRunId"] = node_run_id
    return out


def canonical_attestation_bytes(payload: dict[str, Any]) -> bytes:
    """RFC 8785 canonical JSON of an ``attestationPayload``.

    The payload is flat, with string and integer members only, so JCS reduces to:
    members sorted by code point, no whitespace, UTF-8, integers without
    exponent or fraction. Refuses unknown members, ``None`` values and
    non-integer numbers rather than guessing how a later verifier would encode
    them — the whole point is that both sides produce identical bytes.
    """
    unknown = set(payload) - set(ATTESTATION_FIELDS)
    if unknown:
        raise ValueError(f"attestation payload has unsigned members: {sorted(unknown)}")
    missing = [f for f in _ATTESTATION_REQUIRED if f not in payload]
    if missing:
        raise ValueError(f"attestation payload missing required members: {missing}")
    for key, value in payload.items():
        if value is None:
            raise ValueError(f"attestation payload member {key!r} is null; omit it instead")
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise TypeError(f"attestation payload member {key!r} must be a string or integer")
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


# ---------------------------------------------------------------------------
# Owner-side: the stamp for a write (Assets / Entities)
# ---------------------------------------------------------------------------

#: Principal types as the authorizer names them → provenance origin and actor kind.
_PRINCIPAL_ORIGINS: Final = {
    "user": (ORIGIN_USER, "user"),
    "api_key": (ORIGIN_USER, "api_key"),
    "service": (ORIGIN_SYSTEM, "service"),
}


def normalize_contribution(raw: Any) -> dict[str, Any] | None:
    """A contract-shaped contribution from a body/stored record, or ``None``.

    The owner-side twin of the SDK's normaliser: keeps only the contract's fields,
    requires ``invocationId`` and ``model``, reads an unverifiable attestation as
    ``asserted``.
    """
    if not isinstance(raw, dict):
        return None
    invocation_id = raw.get("invocationId") or raw.get("invocation_id")
    model = _snapshot_of(raw.get("model"), "model")
    if not isinstance(invocation_id, str) or not invocation_id.strip() or model is None:
        return None
    role = raw.get("role")
    out: dict[str, Any] = {
        "role": role.strip() if isinstance(role, str) and role.strip() else "generation",
        "invocationId": invocation_id.strip(),
        "model": model,
        "assurance": ASSURANCE_ASSERTED,
    }
    prompt = _snapshot_of(raw.get("prompt"), "prompt")
    if prompt is not None:
        out["prompt"] = prompt
    provider = _snapshot_of(raw.get("provider"), "provider")
    if provider is not None:
        out["provider"] = provider
    inline = _inline_prompt_of(raw.get("inlinePrompt"))
    if inline is not None:
        out["inlinePrompt"] = inline
    parameters = sanitize_parameters(raw.get("parameters"))
    if parameters:
        out["parameters"] = parameters
    for key in ("enforcementMode", "invokedAt", "sourceStep", "sourceNodeRunId", "promptAlias"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    hops = raw.get("hops")
    if isinstance(hops, int) and not isinstance(hops, bool) and hops >= 0:
        out["hops"] = hops
    attestation = raw.get("attestation")
    if isinstance(attestation, dict) and attestation.get("scheme") and attestation.get("signature"):
        out["attestation"] = dict(attestation)
        if raw.get("assurance") == ASSURANCE_ATTESTED:
            out["assurance"] = ASSURANCE_ATTESTED
    return out


def _inline_prompt_of(raw: Any) -> dict[str, Any] | None:
    """A body's inline prompt, re-derived from its text (the id is never trusted).

    A caller that sends only a preview with the original full-text id cannot be
    verified, so the owner keeps the id it can compute from what it received —
    unless the body says the text was truncated, in which case the claimed id is
    kept when it is well-formed (the full text never reached the owner).
    """
    if not isinstance(raw, dict):
        return None
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    claimed_length = raw.get("length")
    truncated = (
        bool(raw.get("truncated"))
        and isinstance(claimed_length, int)
        and claimed_length > len(text)
    )
    if truncated:
        ident = raw.get("id")
        if not (isinstance(ident, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", ident)):
            return None
        return {
            "id": ident,
            "text": text[:INLINE_PROMPT_MAX_CHARS],
            "length": int(claimed_length),
            "truncated": True,
        }
    return inline_prompt(text)


def _snapshot_of(raw: Any, kind: str) -> dict[str, Any] | None:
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
        out["version"] = int(version) if version.strip().isdigit() else version.strip()
    coordinate = raw.get("coordinate")
    if isinstance(coordinate, str) and coordinate.strip():
        out["coordinate"] = coordinate.strip()
    return out


def contribution_from_generated_by(
    block: Any, *, role: str = "generation"
) -> dict[str, Any] | None:
    """A contribution from a legacy single ``generatedBy`` block, identities only.

    For writers that still send the single block. Needs the block's
    ``invocationId`` — without the join to the call there is no contribution.
    Names read as empty, never guessed.
    """
    if not isinstance(block, dict):
        return None
    get = lambda camel, snake: block.get(camel, block.get(snake))  # noqa: E731
    invocation_id = get("invocationId", "invocation_id")
    model_id = get("modelId", "model_id")
    if not invocation_id or not model_id:
        return None
    provider_id = get("providerId", "provider_id")
    raw: dict[str, Any] = {
        "role": role,
        "invocationId": invocation_id,
        "model": {
            "id": str(model_id),
            "coordinate": f"{provider_id}/{model_id}" if provider_id else str(model_id),
        },
        "enforcementMode": get("enforcementMode", "enforcement_mode"),
        "sourceStep": get("sourceStep", "source_step"),
        "sourceNodeRunId": get("sourceNodeRunId", "source_node_run_id"),
        "hops": get("hops", "hops"),
    }
    prompt_id = get("promptId", "prompt_id")
    if prompt_id:
        raw["prompt"] = {"id": str(prompt_id), "version": get("promptVersion", "prompt_version")}
    contribution = normalize_contribution(raw)
    alias = get("promptAlias", "prompt_alias")
    if contribution is not None and alias and "prompt" in contribution:
        contribution["promptAlias"] = str(alias)
    return contribution


def _writer_run_of(raw: Any, *, node_run_id: str) -> dict[str, Any] | None:
    """The contract ``writerRun`` from what the Pipelines verification returned."""
    if not isinstance(raw, dict):
        return None
    execution_id = raw.get("executionId")
    pipeline = _snapshot_of(raw.get("pipeline"), "pipeline")
    node = _snapshot_of(raw.get("node"), "node")
    if not execution_id or pipeline is None:
        return None
    if node is None:
        node = {"kind": "node", "id": "", "nameAtWrite": ""}
    return writer_run(
        execution_id=str(execution_id),
        node_run_id=node_run_id,
        pipeline=pipeline,
        node=node,
        node_instance_id=raw.get("nodeInstanceId") or None,
        manifest_digest=raw.get("manifestDigest") or None,
        is_test=raw.get("isTest") if isinstance(raw.get("isTest"), bool) else None,
        is_draft=raw.get("isDraft") if isinstance(raw.get("isDraft"), bool) else None,
    )


def stamp_for_write(
    *,
    principal_type: str | None,
    principal_id: str | None,
    user_id: str | None,
    run_id: str | None,
    verified_writer_run: dict[str, Any] | None,
    contributions: list[dict[str, Any]] | None = None,
    legacy_generated_by: Any = None,
    producer_label: str | None = None,
    derived_from: list[dict[str, Any]] | None = None,
    written_at: str,
    connector_id: str | None = None,
    verified_agent_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``Provenance`` stamp an OWNER records for one write.

    * A write the Agents service verified as an agent run (``verified_agent_run``,
      from :func:`shared_utilities.agent_runs.verify_agent_run` — never from the
      body) is ``origin: agent`` with the agent as actor, the user it acted for as
      ``agentRun.principal``, and ONE contribution the owner builds itself: the
      agent's own model, keyed on the agent invocation. Body contributions of an
      agent write are dropped — a tool call's arguments are the model's words, not
      a verified record of calls.

    * A write with a verified run is ``origin: pipeline`` with the Pipelines
      service's ``writerRun`` snapshot and the pipeline as actor.
    * A write with an UNVERIFIED run id is attributed to its principal (never to a
      pipeline it could not prove), keeps the claimed run id under
      ``unverifiedNodeRunId`` so nothing is lost, and carries NO contributions —
      a prompt/model attribution is only recorded for a run that verified.
    * Everything else is attributed to its principal (``user`` / ``api_key`` →
      origin ``user``; ``service`` → origin ``system``); a connector write passes
      ``connector_id`` and becomes ``origin: connector``.

    Contributions are the body's contract list; a legacy single ``generatedBy``
    block is accepted only when no list came, and only as an identities-only
    contribution. Contributions from a write with NO run are dropped: a person or
    an api key cannot label their own edit as a model's output.
    """
    writer = _writer_run_of(verified_writer_run, node_run_id=run_id or "") if run_id else None
    normalized: list[dict[str, Any]] = []
    # Prompt/model contributions are a claim about what a VERIFIED run did.
    # With an unverified run id the write is attributed to its principal below,
    # and a principal cannot label its own edit as a model's output any more than
    # a write with no run id can — so the contributions go the same way: dropped.
    if writer is not None:
        seen: set[str] = set()
        for raw in contributions or []:
            c = normalize_contribution(raw)
            if c is not None and c["invocationId"] not in seen:
                seen.add(c["invocationId"])
                normalized.append(c)
        if not normalized:
            legacy = contribution_from_generated_by(legacy_generated_by)
            if legacy is not None:
                normalized.append(legacy)

    if writer is None and verified_agent_run:
        agent_stamp = _agent_stamp(
            verified_agent_run,
            user_id=user_id,
            principal_type=principal_type,
            written_at=written_at,
            derived_from=derived_from,
            producer_label=producer_label,
        )
        if agent_stamp is not None:
            return agent_stamp

    if writer is not None:
        out = stamp(
            origin=ORIGIN_PIPELINE,
            actor=ref("pipeline", writer["pipeline"]["id"]),
            written_at=written_at,
            writer_run=writer,
            contributions=normalized,
            derived_from=derived_from,
            producer_label=producer_label,
        )
    else:
        if connector_id:
            origin, actor = ORIGIN_CONNECTOR, ref("connector", connector_id)
        else:
            origin, kind = _PRINCIPAL_ORIGINS.get(principal_type or "user", (ORIGIN_USER, "user"))
            actor_id = (principal_id or user_id or "").strip() or "unknown"
            actor = ref(kind, actor_id)
        out = stamp(
            origin=origin,
            actor=actor,
            written_at=written_at,
            contributions=normalized,
            derived_from=derived_from,
            producer_label=producer_label,
        )
        if run_id:
            out["unverifiedNodeRunId"] = run_id
    return out


def _agent_stamp(
    verified: dict[str, Any],
    *,
    user_id: str | None,
    principal_type: str | None,
    written_at: str,
    derived_from: list[dict[str, Any]] | None,
    producer_label: str | None,
) -> dict[str, Any] | None:
    """The stamp for a write the Agents service verified (see ``stamp_for_write``)."""
    invocation_id = verified.get("invocationId")
    agent = _snapshot_of(verified.get("agent"), "agent")
    if not isinstance(invocation_id, str) or not invocation_id or agent is None:
        return None
    # The person the agent acted for, as the Agents service recorded the run's
    # launcher — not the calling principal, which for a gateway call is the
    # agents-runtime SERVICE. Falls back to the request's user when the record
    # names none.
    principal = None
    principal_id = verified.get("principalId") or user_id
    if principal_id:
        principal = ref("user", str(principal_id))
    run = agent_run(
        invocation_id=invocation_id,
        agent=agent,
        session_id=verified.get("sessionId") or None,
        kind=verified.get("kind") or None,
        tool=verified.get("tool") or None,
        principal=principal,
    )
    contributions: list[dict[str, Any]] = []
    model = _snapshot_of(verified.get("model"), "model")
    if model is not None:
        contributions.append(
            contribution(role="agent", invocation_id=invocation_id, model=model, hops=0)
        )
    return stamp(
        origin=ORIGIN_AGENT,
        actor=ref("agent", agent["id"]),
        written_at=written_at,
        agent_run=run,
        contributions=contributions,
        derived_from=derived_from,
        producer_label=producer_label,
    )


def stamp_for_model_write(
    *,
    saved_by: str,
    contributions: list[dict[str, Any]] | None,
    derived_from: list[dict[str, Any]] | None,
    written_at: str,
    verified_agent_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The stamp for media the Models service produced and a user saved.

    When an agent asked for the save and the Agents service verified that run
    (``verified_agent_run``), the stamp also carries ``agentRun``: still
    ``origin: model`` (a model made the media), with the run that saved it.

    ``origin: model`` (the contract's reserved origin for generated media
    registered from an invocation), the saving user as actor. Unlike a user write,
    the contributions ARE kept: the declarer is the Models service, the authority
    on its own invocations — the owner accepts this only from that service
    principal (see the assets provenance-declaration route).
    """
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in contributions or []:
        c = normalize_contribution(raw)
        if c is not None and c["invocationId"] not in seen:
            seen.add(c["invocationId"])
            normalized.append(c)
    refs = [
        artifact(str(d.get("kind") or "asset"), str(d["id"]))
        for d in derived_from or []
        if isinstance(d, dict) and isinstance(d.get("id"), str) and d["id"].strip()
    ]
    run = None
    if verified_agent_run:
        agent = _snapshot_of(verified_agent_run.get("agent"), "agent")
        invocation_id = verified_agent_run.get("invocationId")
        if agent is not None and isinstance(invocation_id, str) and invocation_id:
            run = agent_run(
                invocation_id=invocation_id,
                agent=agent,
                session_id=verified_agent_run.get("sessionId") or None,
                kind=verified_agent_run.get("kind") or None,
                tool="POST /models/jobs/{jobId}/save",
                principal=ref("user", (saved_by or "").strip() or "unknown"),
            )
    return stamp(
        origin=ORIGIN_MODEL,
        actor=ref("user", (saved_by or "").strip() or "unknown"),
        written_at=written_at,
        contributions=normalized,
        derived_from=refs,
        agent_run=run,
    )


# ---------------------------------------------------------------------------
# Search projection (flat keywords; a projection OF the stamp, never a second record)
# ---------------------------------------------------------------------------


def search_projection(stamp_: Any) -> dict[str, Any]:
    """Flat, filterable facets derived from a stamp for a search document.

    Identities AND the names as they were at write time, so "find everything
    produced by the prompt that was called *Pegasus News Segments*" works without
    a catalog join and keeps working after a rename (the owner's name history is
    what maps the old name to today's).
    """
    stamp_ = normalize_stamp(stamp_)
    if not stamp_:
        return {}
    out: dict[str, Any] = {"origin": stamp_["origin"]}
    actor = stamp_.get("actor") or {}
    if actor.get("kind") and actor.get("id"):
        out["actor"] = f"{actor['kind']}:{actor['id']}"
    writer = stamp_.get("writerRun") or {}
    if writer.get("executionId"):
        out["execution_id"] = writer["executionId"]
    if writer.get("nodeRunId"):
        out["run_id"] = writer["nodeRunId"]
    pipeline = writer.get("pipeline") or {}
    if pipeline.get("id"):
        out["pipeline_id"] = pipeline["id"]
    if pipeline.get("nameAtWrite"):
        out["pipeline_name"] = pipeline["nameAtWrite"]
    node = writer.get("node") or {}
    if node.get("coordinate") or node.get("id"):
        out["node"] = node.get("coordinate") or node["id"]
    if stamp_.get("producerLabel"):
        out["producer_label"] = stamp_["producerLabel"]
    agent_run_ = stamp_.get("agentRun") or {}
    agent = agent_run_.get("agent") or {}
    if agent.get("id"):
        out["agent_id"] = agent["id"]
        if agent.get("nameAtWrite"):
            out["agent_name"] = agent["nameAtWrite"]
    if agent_run_.get("invocationId"):
        out["agent_invocation_id"] = agent_run_["invocationId"]
    inline_prompt_ids: list[str] = []
    provider_ids: list[str] = []
    prompt_ids: list[str] = []
    prompt_names: list[str] = []
    model_ids: list[str] = []
    model_names: list[str] = []
    invocation_ids: list[str] = []
    for c in stamp_.get("contributions") or []:
        if c.get("invocationId") and c["invocationId"] not in invocation_ids:
            invocation_ids.append(c["invocationId"])
        prompt = c.get("prompt") or {}
        if prompt.get("id") and prompt["id"] not in prompt_ids:
            prompt_ids.append(prompt["id"])
            if prompt.get("nameAtWrite"):
                prompt_names.append(prompt["nameAtWrite"])
        inline = c.get("inlinePrompt") or {}
        if inline.get("id") and inline["id"] not in inline_prompt_ids:
            inline_prompt_ids.append(inline["id"])
        model = c.get("model") or {}
        coordinate = model.get("coordinate") or ""
        provider = (c.get("provider") or {}).get("id") or (
            coordinate.split("/", 1)[0] if "/" in coordinate else ""
        )
        if provider and provider not in provider_ids:
            provider_ids.append(provider)
        key = model.get("coordinate") or model.get("id")
        if key and key not in model_ids:
            model_ids.append(key)
            if model.get("nameAtWrite"):
                model_names.append(model["nameAtWrite"])
    if invocation_ids:
        out["invocation_ids"] = invocation_ids
    if prompt_ids:
        out["prompt_ids"] = prompt_ids
    if prompt_names:
        out["prompt_names"] = prompt_names
    if model_ids:
        out["model_ids"] = model_ids
    if model_names:
        out["model_names"] = model_names
    if provider_ids:
        out["provider_ids"] = provider_ids
    if inline_prompt_ids:
        out["inline_prompt_ids"] = inline_prompt_ids
    if stamp_.get("writtenAt"):
        out["written_at"] = stamp_["writtenAt"]
    return out
