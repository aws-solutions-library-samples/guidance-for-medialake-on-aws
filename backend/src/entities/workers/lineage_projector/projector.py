"""Lineage event → openCypher statement derivation.

Pure derivation logic for the entities lineage projector. Each function maps
one contract-library event detail to an ordered list of idempotent openCypher
MERGE statements (built via ``neptune_client.queries``), with **no** AWS calls
and **no synchronous read-backs** — events are self-contained, and every
referenced vertex is get-or-created as a stub keyed by its deterministic id
(``domain.lineage_ids``), so events tolerate any arrival order
(``Completed``-before-``Started`` included) and re-delivery is a no-op.

Edge derivations:

- ``PipelineRun -OF_PIPELINE-> PipelineVersion`` (digest-keyed identity —
  vertices keyed on ``{pipelineId}:{manifestDigest}`` survive draft sweeps)
- ``PipelineRun -HAS_STEP-> NodeRun``
- ``PipelineRun -PROCESSED-> Asset`` (from consumed asset inputs, and from the
  run's subject assets on ``ExecutionStarted`` / ``ExecutionCompleted`` /
  ``ExecutionFailed``)
- ``NodeRun -USED_NODE-> NodeVersion``
- ``NodeRun -CONSUMED-> Representation``
- ``NodeRun -GENERATED-> Representation | Component | MetaVersion``
  (MetaVersions join via ``created_by_run_id == node_run_id``)
- ``NodeRun -USED_MODEL-> ModelVersion`` / ``NodeRun -USED_PROMPT-> PromptVersion``
  (open-content optional fields; recorded when the producer carries them)
- ``NodeRun -SPAWNED-> PipelineRun`` (via ``parent_node_run_id``)
- ``Asset -HAS_REPRESENTATION-> Representation``,
  ``Representation -HAS_COMPONENT-> Component``,
  ``Representation -PRODUCED_BY-> NodeRun``,
  ``Representation -DERIVED_FROM-> Representation``
  (from ``RepresentationRegistered``)
- ``Representation -PRODUCED_BY-> ModelInvocation`` +
  ``ModelInvocation -GENERATED-> Representation`` and
  ``ModelInvocation -USED_MODEL-> ModelVersion``
  (generated media: no NodeRun and no pipeline run exists, so the same
  ``PRODUCED_BY`` label carries the other kind of producer and the one-hop
  provenance read reaches it by the same traversal)

Test executions project flagged ``is_test`` on the run vertex
(``execution_mode == "test"``).

COST ATTRIBUTION
----------------
A ``USED_MODEL`` edge carries the cost of that use when the producer reports it,
so "which model cost this run" and "which runs drive this model's cost" are
traversals rather than a join across storage tiers. Cost lives on the EDGE and is
never aggregated onto a vertex — see ``_cost_edge_properties`` for why a running
total in a graph is not safe under at-least-once delivery. The ledger of record
is still hot DynamoDB → warm OpenSearch → cold Iceberg.
"""

from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from domain.lineage_ids import (
    agent_run_vertex_id,
    agent_vertex_id,
    edge_id,
    inline_prompt_vertex_id,
    meta_version_vertex_id,
    model_invocation_vertex_id,
    model_version_vertex_id,
    node_run_vertex_id,
    node_version_vertex_id,
    pipeline_run_vertex_id,
    pipeline_version_vertex_id,
    prompt_version_vertex_id,
    representation_vertex_id,
)
from neptune_client.queries import merge_edge, merge_vertex

logger = logging.getLogger(__name__)


def _merge_edge(
    from_id: str, to_id: str, label: str, tenant_id: str, properties: dict[str, Any] | None = None
) -> str:
    """Idempotent edge MERGE with a deterministic edge id property.

    ``properties`` are merged onto the edge in addition to its identity. They are
    SET, not accumulated — see :func:`_cost_edge_properties` for why nothing in
    this graph keeps a running total.
    """
    return merge_edge(
        from_id=from_id,
        to_id=to_id,
        label=label,
        properties={"id": edge_id(from_id, label, to_id), **(properties or {})},
        tenant_id=tenant_id,
    )


#: Scale used for the integer money property, matching the cold tier's
#: ``decimal(38,12)`` exactly so the two cannot disagree by rounding.
_COST_SCALE = Decimal(10) ** 12

#: The quantum ``_COST_SCALE`` implies. Amounts are rounded to it before anything
#: derives from them, so ``cost_amount`` and ``cost_pico`` are always the same
#: value at the same precision.
_COST_QUANTUM = Decimal(1).scaleb(-12)

#: Neptune stores an integer property as a signed 64-bit long. A pico amount past
#: this cannot be written, and the failure takes the whole projection with it.
_MAX_NEPTUNE_LONG = 2**63 - 1


def _cost_edge_properties(cost: Any) -> dict[str, Any]:
    """Project an optional ``cost`` block onto edge properties.

    Accepts ``{amount, currency, status}`` where ``amount`` is a decimal STRING —
    the shape every cost surface in this platform already uses.

    TWO DELIBERATE CHOICES
    ----------------------
    **The amount is stored twice, and neither is a float.** ``cost_amount`` is the
    exact decimal string, for display and for reconciliation against the ledger.
    ``cost_pico`` is the same value as an integer in units of 1e-12, so a
    traversal can ``sum()`` and ``order by`` in the graph with exact integer
    arithmetic. Storing a double would put binary-float rounding into money for
    the sake of a ranking query; storing only the string would make the graph
    unable to rank at all. Pico-dollars in an int64 top out around nine million
    dollars per traversal sum, which is well past any per-tenant model spend.

    **Nothing is aggregated onto the run vertices.** It is tempting to keep a
    ``NodeRun.total_cost`` so a dashboard needs no traversal, but a graph MERGE
    SETs a property rather than adding to it — so a redelivered lineage event
    either overwrites the total (losing the other edges' contribution) or, if
    written as an increment, double-counts. Per-edge cost plus summing at read
    time is idempotent under at-least-once delivery, which is the only property
    that matters here. The ledger of record remains hot DynamoDB → warm
    OpenSearch → cold Iceberg; this is attribution for traversal, not accounting.
    """
    if not isinstance(cost, dict):
        return {}
    raw_amount = cost.get("amount")
    if raw_amount is None or raw_amount == "":
        return {}
    try:
        amount = Decimal(str(raw_amount))
    except (InvalidOperation, ValueError):
        # A malformed amount must not take the whole lineage projection down —
        # the edge itself is still worth writing, and a missing cost property is
        # visibly missing rather than silently wrong.
        logger.warning("Ignoring unparseable cost amount on lineage event", extra={"cost": cost})
        return {}
    if not amount.is_finite():
        return {}
    # Quantized to the stored scale BEFORE anything derives from it, so the two
    # properties cannot disagree: cost_amount kept every input digit while
    # cost_pico rounded to 12 places, and the docstring claims they are the same
    # value. decimal(38,12) is the cold tier's precision, so 12 is the platform's.
    try:
        amount = amount.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        # More integer digits than the scale can express. Treated exactly like an
        # unparseable amount: the edge is still written and the cost property is
        # visibly missing.
        logger.warning("Ignoring out-of-range cost amount on lineage event", extra={"cost": cost})
        return {}

    pico = int((amount * _COST_SCALE).to_integral_value(rounding=ROUND_HALF_UP))
    if abs(pico) > _MAX_NEPTUNE_LONG:
        # Neptune stores an integer property as a 64-bit long. An amount like
        # Decimal("1e30") is finite and would produce a 42-digit integer, so the
        # write fails and takes the WHOLE lineage projection for that record with
        # it — precisely the outcome the malformed-amount branch above exists to
        # avoid. Dropped the same way, for the same reason.
        logger.warning("Ignoring cost amount too large for a Neptune long", extra={"cost": cost})
        return {}

    properties: dict[str, Any] = {
        "cost_amount": format(amount, "f"),
        "cost_pico": pico,
        "currency": str(cost.get("currency") or "USD"),
    }
    # Carried so a sum can tell "unknown" from "zero" — the distinction every
    # other tier is careful to preserve.
    if cost.get("status"):
        properties["cost_status"] = str(cost["status"])
    return properties


def _pipeline_context_queries(detail: dict[str, Any], tenant_id: str) -> list[str]:
    """Shared PipelineVersion/PipelineRun/HAS_STEP/USED_NODE derivations.

    Emitted from BOTH ``NodeRunStarted`` and ``NodeRunCompleted`` so the graph
    is complete regardless of which event arrives (or arrives first).
    """
    queries: list[str] = []

    pipeline = detail.get("pipeline") or {}
    pipeline_id = pipeline.get("pipelineId")
    manifest_digest = pipeline.get("manifestDigest")
    pipeline_run_id = detail.get("pipeline_run_id")
    node_run_id = detail["node_run_id"]
    run_vid = node_run_vertex_id(node_run_id)

    # PipelineVersion — keyed on the authoritative manifest digest.
    pipeline_version_vid: str | None = None
    if pipeline_id and manifest_digest:
        pipeline_version_vid = pipeline_version_vertex_id(pipeline_id, manifest_digest)
        version_props: dict[str, Any] = {
            "id": pipeline_version_vid,
            "pipeline_id": pipeline_id,
            "manifest_digest": manifest_digest,
        }
        if pipeline.get("pipelineVersion") is not None:
            version_props["pipeline_version"] = str(pipeline["pipelineVersion"])
        if pipeline.get("draftId"):
            version_props["draft_id"] = pipeline["draftId"]
        queries.append(merge_vertex("PipelineVersion", version_props, tenant_id))

    # PipelineRun + OF_PIPELINE + HAS_STEP.
    if pipeline_run_id:
        pipeline_run_vid = pipeline_run_vertex_id(pipeline_run_id)
        run_props: dict[str, Any] = {
            "id": pipeline_run_vid,
            "pipeline_run_id": pipeline_run_id,
        }
        if pipeline_id:
            run_props["pipeline_id"] = pipeline_id
        queries.append(merge_vertex("PipelineRun", run_props, tenant_id))
        if pipeline_version_vid:
            queries.append(
                _merge_edge(pipeline_run_vid, pipeline_version_vid, "OF_PIPELINE", tenant_id)
            )
        queries.append(_merge_edge(pipeline_run_vid, run_vid, "HAS_STEP", tenant_id))

        # SPAWNED — the enclosing NodeRun spawned this PipelineRun
        # (nested pipeline / fan-out; parent stub get-or-created).
        parent_node_run_id = detail.get("parent_node_run_id")
        if parent_node_run_id:
            parent_vid = node_run_vertex_id(parent_node_run_id)
            queries.append(
                merge_vertex(
                    "NodeRun",
                    {"id": parent_vid, "node_run_id": parent_node_run_id},
                    tenant_id,
                )
            )
            queries.append(_merge_edge(parent_vid, pipeline_run_vid, "SPAWNED", tenant_id))

    # NodeVersion (shared, get-or-create) + USED_NODE.
    node_id = detail.get("node_id")
    node_version = detail.get("node_version")
    if node_id and node_version:
        node_version_vid = node_version_vertex_id(node_id, node_version)
        queries.append(
            merge_vertex(
                "NodeVersion",
                {"id": node_version_vid, "node_id": node_id, "node_version": node_version},
                tenant_id,
            )
        )
        queries.append(_merge_edge(run_vid, node_version_vid, "USED_NODE", tenant_id))

    return queries


def _consumed_queries(detail: dict[str, Any], tenant_id: str) -> list[str]:
    """Derive CONSUMED (rep inputs) + PROCESSED (asset inputs) edges.

    ``consumed`` is an additive open-content field carried by the node
    middleware as ``[{kind, id, asset_id?, purpose?}]``.
    """
    queries: list[str] = []
    run_vid = node_run_vertex_id(detail["node_run_id"])
    pipeline_run_id = detail.get("pipeline_run_id")

    processed_asset_ids: set[str] = set()
    for item in detail.get("consumed") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        kind = item.get("kind")
        if kind == "representation":
            rep_vid = representation_vertex_id(item["id"])
            rep_props: dict[str, Any] = {"id": rep_vid, "representation_id": item["id"]}
            if item.get("asset_id"):
                rep_props["asset_id"] = item["asset_id"]
                processed_asset_ids.add(item["asset_id"])
            queries.append(merge_vertex("Representation", rep_props, tenant_id))
            queries.append(_merge_edge(run_vid, rep_vid, "CONSUMED", tenant_id))
        elif kind == "asset":
            processed_asset_ids.add(item["id"])

    # PROCESSED — the pipeline run touched these assets.
    if pipeline_run_id:
        pipeline_run_vid = pipeline_run_vertex_id(pipeline_run_id)
        for asset_id in sorted(processed_asset_ids):
            queries.append(merge_vertex("Asset", {"id": asset_id}, tenant_id))
            queries.append(_merge_edge(pipeline_run_vid, asset_id, "PROCESSED", tenant_id))

    return queries


def _tool_version_queries(detail: dict[str, Any], tenant_id: str) -> list[str]:
    """Derive USED_MODEL / USED_PROMPT edges from optional open-content fields.

    Accepted shapes (single object or list of objects):
    ``used_model: {model_id|modelId, version, cost?}`` and
    ``used_prompt: {prompt_id|promptId, version}``.

    ``cost`` is optional and, when present, is projected onto the ``USED_MODEL``
    edge — ``{amount, currency, status}`` with a decimal-string amount. A prompt
    has no cost of its own: what a prompt costs IS the model call it drove, and
    recording it on both edges would double-count it in any traversal that walks
    them together.
    """
    queries: list[str] = []
    run_vid = node_run_vertex_id(detail["node_run_id"])

    def _as_list(value: Any) -> list[dict[str, Any]]:
        if isinstance(value, dict):
            return [value]
        if isinstance(value, list):
            return [v for v in value if isinstance(v, dict)]
        return []

    for model in _as_list(detail.get("used_model")):
        model_id = model.get("model_id") or model.get("modelId")
        version = model.get("version")
        if not (model_id and version is not None):
            continue
        model_vid = model_version_vertex_id(model_id, str(version))
        queries.append(
            merge_vertex(
                "ModelVersion",
                {"id": model_vid, "model_id": model_id, "version": str(version)},
                tenant_id,
            )
        )
        queries.append(
            _merge_edge(
                run_vid,
                model_vid,
                "USED_MODEL",
                tenant_id,
                # Optional, same open-content contract as used_model itself:
                # recorded when the producer carries it. This is what makes
                # "which model cost this run" and "which runs drive this model's
                # cost" answerable by traversal rather than by joining tiers.
                _cost_edge_properties(model.get("cost")),
            )
        )

    for prompt in _as_list(detail.get("used_prompt")):
        prompt_id = prompt.get("prompt_id") or prompt.get("promptId")
        version = prompt.get("version")
        if not (prompt_id and version is not None):
            continue
        prompt_vid = prompt_version_vertex_id(prompt_id, str(version))
        queries.append(
            merge_vertex(
                "PromptVersion",
                {"id": prompt_vid, "prompt_id": prompt_id, "version": str(version)},
                tenant_id,
            )
        )
        queries.append(_merge_edge(run_vid, prompt_vid, "USED_PROMPT", tenant_id))

    # ``model_invocations`` — what the node middleware ACTUALLY emits on
    # NodeRunCompleted (``ctx.record_model_invocation``). The ``used_*`` shapes
    # above were the planned contract; no runtime ever sent them, so until this
    # branch existed no real run projected a USED_PROMPT or USED_MODEL edge and
    # "which runs used prompt X v3" had no answer in the graph.
    for invocation in _as_list(detail.get("model_invocations")):
        queries += _invocation_queries(run_vid, invocation, tenant_id)

    return queries


def _snapshot_props(snapshot: Any, prefix: str) -> dict[str, Any]:
    """Vertex properties from a contract ``resourceSnapshot`` (id, version, coordinate, name)."""
    if not isinstance(snapshot, dict):
        return {}
    out: dict[str, Any] = {}
    if snapshot.get("id"):
        out[f"{prefix}_id"] = str(snapshot["id"])
    if snapshot.get("version") is not None:
        out["version"] = str(snapshot["version"])
    if snapshot.get("coordinate"):
        out["coordinate"] = str(snapshot["coordinate"])
    if snapshot.get("nameAtWrite"):
        out["name_at_write"] = str(snapshot["nameAtWrite"])
    return out


def _contribution_queries(
    subject_vid: str, contribution: dict[str, Any], tenant_id: str, *, subject_edge: str
) -> list[str]:
    """Project ONE provenance-contract ``generationContribution``.

    The call becomes a ``ModelInvocation`` vertex keyed on its invocation id — the
    same vertex ``ModelInvoked`` from the Models service lands on, so the writer's
    claim and the service's record converge on one node. The subject (the NodeRun
    that called, or the MetaVersion/Representation the value landed in) hangs off
    it by ``subject_edge``; the invocation hangs off the ``PromptVersion`` (keyed on
    the prompt's stable id) and the ``ModelVersion`` (keyed on the provider
    coordinate). The subject ALSO gets direct ``USED_PROMPT`` / ``USED_MODEL``
    edges so "which versions came from prompt X v3" stays a one-hop read.

    Name snapshots travel onto the vertices as ``name_at_write`` — the graph can
    label a prompt or model without a catalog read, and a rename never rewrites
    what was recorded.
    """
    queries: list[str] = []
    invocation_id = contribution.get("invocationId") or contribution.get("invocation_id")
    model = contribution.get("model") if isinstance(contribution.get("model"), dict) else None
    prompt = contribution.get("prompt") if isinstance(contribution.get("prompt"), dict) else None
    if not invocation_id or not model or not model.get("id"):
        # Legacy single-block attribution (prompt_id / model_id keys) — identities only.
        return _legacy_invocation_queries(subject_vid, contribution, tenant_id)

    invocation_vid = model_invocation_vertex_id(str(invocation_id))
    invocation_props: dict[str, Any] = {"id": invocation_vid, "invocation_id": str(invocation_id)}
    for key, prop in (
        ("role", "role"),
        ("invokedAt", "invoked_at"),
        ("enforcementMode", "enforcement_mode"),
    ):
        if contribution.get(key):
            invocation_props[prop] = contribution[key]
    if contribution.get("assurance"):
        invocation_props["assurance"] = contribution["assurance"]
    queries.append(merge_vertex("ModelInvocation", invocation_props, tenant_id))
    edge_props = {"role": contribution["role"]} if contribution.get("role") else None
    if contribution.get("hops") is not None:
        edge_props = {**(edge_props or {}), "hops": str(contribution["hops"])}
    queries.append(_merge_edge(subject_vid, invocation_vid, subject_edge, tenant_id, edge_props))

    coordinate = str(model.get("coordinate") or model["id"])
    provider = coordinate.split("/", 1)[0] if "/" in coordinate else "unknown"
    model_vid = model_version_vertex_id(coordinate.split("/", 1)[-1], provider)
    model_props = {"id": model_vid, **_snapshot_props(model, "model"), "provider": provider}
    queries.append(merge_vertex("ModelVersion", model_props, tenant_id))
    queries.append(_merge_edge(invocation_vid, model_vid, "USED_MODEL", tenant_id))
    queries.append(_merge_edge(subject_vid, model_vid, "USED_MODEL", tenant_id))

    if prompt and prompt.get("id") and prompt.get("version") is not None:
        prompt_vid = prompt_version_vertex_id(str(prompt["id"]), str(prompt["version"]))
        prompt_props = {"id": prompt_vid, **_snapshot_props(prompt, "prompt")}
        queries.append(merge_vertex("PromptVersion", prompt_props, tenant_id))
        queries.append(_merge_edge(invocation_vid, prompt_vid, "USED_PROMPT", tenant_id))
        queries.append(_merge_edge(subject_vid, prompt_vid, "USED_PROMPT", tenant_id))
    inline = contribution.get("inlinePrompt")
    if isinstance(inline, dict) and str(inline.get("id") or "").startswith("sha256:"):
        # A free-text prompt: one vertex per distinct text (content id), so "what
        # else was made from this prompt" is a one-hop read. A preview only — the
        # text itself stays on the owner's stamp, where the artefact's read
        # permissions already apply.
        inline_vid = inline_prompt_vertex_id(str(inline["id"]))
        inline_props: dict[str, Any] = {
            "id": inline_vid,
            "content_id": str(inline["id"]),
            "preview": str(inline.get("text") or "")[:INLINE_PROMPT_PREVIEW_CHARS],
        }
        if isinstance(inline.get("length"), int):
            inline_props["length"] = inline["length"]
        queries.append(merge_vertex("InlinePrompt", inline_props, tenant_id))
        queries.append(_merge_edge(invocation_vid, inline_vid, "USED_PROMPT", tenant_id))
        queries.append(_merge_edge(subject_vid, inline_vid, "USED_PROMPT", tenant_id))
    return queries


def _legacy_invocation_queries(
    subject_vid: str, invocation: dict[str, Any], tenant_id: str
) -> list[str]:
    """USED_PROMPT / USED_MODEL edges from a legacy single attribution block."""
    queries: list[str] = []
    prompt_id = invocation.get("prompt_id") or invocation.get("promptId")
    version = invocation.get("prompt_version", invocation.get("promptVersion"))
    if prompt_id and version is not None:
        prompt_vid = prompt_version_vertex_id(str(prompt_id), str(version))
        queries.append(
            merge_vertex(
                "PromptVersion",
                {"id": prompt_vid, "prompt_id": str(prompt_id), "version": str(version)},
                tenant_id,
            )
        )
        queries.append(_merge_edge(subject_vid, prompt_vid, "USED_PROMPT", tenant_id))
    model_id = invocation.get("model_id") or invocation.get("modelId")
    if model_id:
        provider = invocation.get("provider_id") or invocation.get("providerId") or "unknown"
        model_vid = model_version_vertex_id(str(model_id), str(provider))
        queries.append(
            merge_vertex("ModelVersion", {"id": model_vid, "model_id": str(model_id)}, tenant_id)
        )
        queries.append(_merge_edge(subject_vid, model_vid, "USED_MODEL", tenant_id))
    return queries


def _invocation_queries(subject_vid: str, invocation: dict[str, Any], tenant_id: str) -> list[str]:
    """One NodeRun-side record: a contract contribution, or a legacy block."""
    return _contribution_queries(subject_vid, invocation, tenant_id, subject_edge="INVOKED")


def _provenance_queries(subject_vid: str, stamp: Any, tenant_id: str) -> list[str]:
    """Project a provenance stamp's contributions and derivations onto ``subject_vid``.

    ``writerRun`` is deliberately not re-projected here: the ``GENERATED`` edge from
    the NodeRun already exists through ``created_by_run_id``, and the pipeline and
    node snapshots are recorded as properties so a label needs no lookup.
    """
    if not isinstance(stamp, dict):
        return []
    queries: list[str] = _agent_run_queries(subject_vid, stamp.get("agentRun"), tenant_id)
    for contribution in stamp.get("contributions") or []:
        if isinstance(contribution, dict):
            queries += _contribution_queries(
                subject_vid, contribution, tenant_id, subject_edge="CONTRIBUTED_BY"
            )
    for artifact in stamp.get("derivedFrom") or []:
        if not isinstance(artifact, dict) or not artifact.get("id"):
            continue
        kind = str(artifact.get("kind") or "")
        if kind == "representation":
            source_vid = representation_vertex_id(str(artifact["id"]))
            queries.append(merge_vertex("Representation", {"id": source_vid}, tenant_id))
        elif kind == "asset":
            source_vid = str(artifact["id"])
            queries.append(merge_vertex("Asset", {"id": source_vid}, tenant_id))
        elif kind in ("segment_version", "meta_version") and artifact.get("version") is not None:
            scope = "asset"
            source_vid = meta_version_vertex_id(
                scope,
                str(artifact["id"]),
                str(artifact.get("namespace") or ""),
                artifact["version"],
            )
            queries.append(merge_vertex("MetaVersion", {"id": source_vid}, tenant_id))
        else:
            continue
        queries.append(_merge_edge(subject_vid, source_vid, "DERIVED_FROM", tenant_id))
    return queries


#: Characters of an inline prompt kept on its graph vertex (a label, not the record).
INLINE_PROMPT_PREVIEW_CHARS = 280


def _agent_run_queries(subject_vid: str, agent_run: Any, tenant_id: str) -> list[str]:
    """``AgentRun -GENERATED-> subject`` and ``AgentRun -RUN_OF-> Agent`` for an agent write.

    The agent twin of the NodeRun ``GENERATED`` edge: the run that wrote the value,
    with the agent as it was named when the run started and the user it acted for.
    """
    if not isinstance(agent_run, dict) or not agent_run.get("invocationId"):
        return []
    agent = agent_run.get("agent") if isinstance(agent_run.get("agent"), dict) else {}
    run_vid = agent_run_vertex_id(str(agent_run["invocationId"]))
    run_props: dict[str, Any] = {"id": run_vid, "invocation_id": str(agent_run["invocationId"])}
    for key, prop in (("sessionId", "session_id"), ("kind", "kind"), ("tool", "tool")):
        if agent_run.get(key):
            run_props[prop] = str(agent_run[key])
    principal = agent_run.get("principal") if isinstance(agent_run.get("principal"), dict) else {}
    if principal.get("id"):
        run_props["principal"] = f"{principal.get('kind') or 'user'}:{principal['id']}"
    queries = [
        merge_vertex("AgentRun", run_props, tenant_id),
        _merge_edge(run_vid, subject_vid, "GENERATED", tenant_id),
    ]
    if agent.get("id"):
        agent_vid = agent_vertex_id(str(agent["id"]))
        queries.append(
            merge_vertex("Agent", {"id": agent_vid, **_snapshot_props(agent, "agent")}, tenant_id)
        )
        queries.append(_merge_edge(run_vid, agent_vid, "RUN_OF", tenant_id))
    return queries


def _stamp_props(stamp: Any) -> dict[str, Any]:
    """Vertex properties summarising a provenance stamp (origin, actor, writer snapshots)."""
    if not isinstance(stamp, dict):
        return {}
    out: dict[str, Any] = {}
    if stamp.get("origin"):
        out["origin"] = stamp["origin"]
    actor = stamp.get("actor") if isinstance(stamp.get("actor"), dict) else {}
    if actor.get("kind") and actor.get("id"):
        out["actor"] = f"{actor['kind']}:{actor['id']}"
    if stamp.get("producerLabel"):
        out["producer_label"] = stamp["producerLabel"]
    agent_run = stamp.get("agentRun") if isinstance(stamp.get("agentRun"), dict) else {}
    agent = agent_run.get("agent") if isinstance(agent_run.get("agent"), dict) else {}
    if agent.get("id"):
        out["agent_id"] = str(agent["id"])
        if agent.get("nameAtWrite"):
            out["agent_name_at_write"] = str(agent["nameAtWrite"])
    if agent_run.get("invocationId"):
        out["agent_invocation_id"] = str(agent_run["invocationId"])
    writer = stamp.get("writerRun") if isinstance(stamp.get("writerRun"), dict) else {}
    pipeline = writer.get("pipeline") if isinstance(writer.get("pipeline"), dict) else {}
    node = writer.get("node") if isinstance(writer.get("node"), dict) else {}
    if pipeline.get("id"):
        out["pipeline_id"] = str(pipeline["id"])
    if pipeline.get("nameAtWrite"):
        out["pipeline_name_at_write"] = str(pipeline["nameAtWrite"])
    if pipeline.get("version") is not None:
        out["pipeline_version"] = str(pipeline["version"])
    if node.get("coordinate"):
        out["node_coordinate"] = str(node["coordinate"])
    if writer.get("nodeInstanceId"):
        out["node_instance_id"] = str(writer["nodeInstanceId"])
    return out


def _node_run_base_props(detail: dict[str, Any]) -> dict[str, Any]:
    """NodeRun identity props shared by Started/Completed projections."""
    props: dict[str, Any] = {
        "id": node_run_vertex_id(detail["node_run_id"]),
        "node_run_id": detail["node_run_id"],
    }
    for field in ("node_instance_id", "pipeline_run_id", "node_id", "node_version"):
        if detail.get(field):
            props[field] = detail[field]
    if detail.get("iteration_key"):
        # Fan-out group is a property, not a vertex: N sibling NodeRuns share
        # node_instance_id and carry distinct iteration_key.
        props["iteration_key"] = detail["iteration_key"]
    # Test executions project flagged is_test on the run vertex.
    execution_mode = detail.get("execution_mode")
    if execution_mode:
        props["execution_mode"] = execution_mode
        props["is_test"] = execution_mode == "test"
    return props


#: ExecutionFailed covers every non-success terminal state; the event itself does not
#: say which, so the vertex records the generic outcome plus the error fields.
_EXECUTION_FAILED_STATUS = "failed"


def _execution_queries(detail: dict[str, Any], run_props: dict[str, Any]) -> list[str]:
    """PipelineRun vertex + ``PROCESSED`` edges to the run's subject assets.

    NodeRun events only carry ``consumed`` for explicit ``{{assets.*}}`` config refs,
    so a triggered run (the common case: an upload starts the default pipeline) never
    named the asset it ran on, and the graph had no PipelineRun -> Asset edge at all.
    The pipelines service's execution events DO carry the subject (``asset_ids``),
    keyed on ``execution_id`` == the NodeRuns' ``pipeline_run_id``.
    """
    tenant_id = detail["tenant_id"]
    execution_id = detail.get("execution_id")
    if not execution_id:
        return []
    pipeline_run_vid = pipeline_run_vertex_id(execution_id)
    props: dict[str, Any] = {"id": pipeline_run_vid, "pipeline_run_id": execution_id}
    if detail.get("pipeline_id"):
        props["pipeline_id"] = detail["pipeline_id"]
    props.update({k: v for k, v in run_props.items() if v not in (None, "")})
    queries = [merge_vertex("PipelineRun", props, tenant_id)]
    for asset_id in sorted({str(a) for a in detail.get("asset_ids") or [] if a}):
        queries.append(merge_vertex("Asset", {"id": asset_id}, tenant_id))
        queries.append(_merge_edge(pipeline_run_vid, asset_id, "PROCESSED", tenant_id))
    return queries


def project_execution_started(detail: dict[str, Any]) -> list[str]:
    """``ExecutionStarted`` → PipelineRun + PROCESSED.

    Deliberately sets no ``status``: the queue does not order a run's events, and a
    late Started must not overwrite the terminal status a Completed already wrote.
    """
    return _execution_queries(detail, {"trigger_source": detail.get("trigger_source")})


def project_execution_completed(detail: dict[str, Any]) -> list[str]:
    """``ExecutionCompleted`` → terminal ``succeeded`` status, duration and subjects."""
    duration = detail.get("duration_seconds")
    return _execution_queries(
        detail,
        {
            "status": "succeeded",
            "duration_seconds": int(duration) if isinstance(duration, int | float) else None,
        },
    )


def project_execution_failed(detail: dict[str, Any]) -> list[str]:
    """``ExecutionFailed`` → terminal ``failed`` status with the error, and subjects."""
    return _execution_queries(
        detail,
        {
            "status": _EXECUTION_FAILED_STATUS,
            "error_type": detail.get("error_type"),
            "failed_state_name": detail.get("failed_state_name"),
        },
    )


def project_node_run_started(detail: dict[str, Any]) -> list[str]:
    """Project a ``NodeRunStarted`` event into idempotent MERGE statements."""
    tenant_id = detail["tenant_id"]
    props = _node_run_base_props(detail)
    if detail.get("started_at"):
        props["started_at"] = detail["started_at"]
    if detail.get("attempt") is not None:
        props["attempt"] = detail["attempt"]

    queries = [merge_vertex("NodeRun", props, tenant_id)]
    queries += _pipeline_context_queries(detail, tenant_id)
    queries += _consumed_queries(detail, tenant_id)
    queries += _tool_version_queries(detail, tenant_id)
    return queries


def project_node_run_completed(detail: dict[str, Any]) -> list[str]:
    """Project a ``NodeRunCompleted`` event into idempotent MERGE statements.

    Tolerates ``Completed``-before-``Started``: the NodeRun vertex is
    get-or-created here with the completion fields; a later ``Started``
    arrival only adds ``started_at``/``attempt`` onto the same vertex.
    """
    tenant_id = detail["tenant_id"]
    props = _node_run_base_props(detail)
    for field in ("status", "completed_at", "started_at", "replay_decision", "outputs_digest"):
        if detail.get(field):
            props[field] = detail[field]
    for field in ("duration_ms", "attempt"):
        if detail.get(field) is not None:
            props[field] = detail[field]
    if detail.get("reused") is not None:
        props["reused"] = detail["reused"]
    error = detail.get("error")
    if isinstance(error, dict) and error.get("code"):
        props["error_code"] = error["code"]

    queries = [merge_vertex("NodeRun", props, tenant_id)]
    queries += _pipeline_context_queries(detail, tenant_id)
    queries += _consumed_queries(detail, tenant_id)
    queries += _tool_version_queries(detail, tenant_id)

    # GENERATED — lineage summary of what this run produced. MetaVersions are
    # intentionally NOT keyed from here (the scope-owner metadata events carry
    # the deterministic key via created_by_run_id); representations/components
    # are projected from both sources onto the same deterministic ids.
    run_vid = node_run_vertex_id(detail["node_run_id"])
    for item in detail.get("generated") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        kind = item.get("kind")
        if kind == "representation":
            rep_vid = representation_vertex_id(item["id"])
            rep_props: dict[str, Any] = {"id": rep_vid, "representation_id": item["id"]}
            if item.get("asset_id"):
                rep_props["asset_id"] = item["asset_id"]
            queries.append(merge_vertex("Representation", rep_props, tenant_id))
            queries.append(_merge_edge(run_vid, rep_vid, "GENERATED", tenant_id))
            queries.append(_merge_edge(rep_vid, run_vid, "PRODUCED_BY", tenant_id))
        elif kind == "component":
            queries.append(merge_vertex("Component", {"id": item["id"]}, tenant_id))
            queries.append(_merge_edge(run_vid, item["id"], "GENERATED", tenant_id))

    return queries


def _meta_version_resource(detail: dict[str, Any]) -> str:
    """The resource a MetaVersion vertex is keyed under.

    A segment-grain event names the NAMESPACE as its ``resource_id`` — a lane version
    has no single segment to point at — so keying the vertex on it would make
    ``appearances.people`` v1 of every asset in the tenant ONE vertex, with every run
    that wrote any of them hanging a ``GENERATED`` edge off it. The lane version
    belongs to its asset, so for that grain the asset id is the key.
    """
    if detail.get("grain") == "segment" and detail.get("asset_id"):
        return str(detail["asset_id"])
    return str(detail.get("resource_id", ""))


def project_metadata_updated(detail: dict[str, Any]) -> list[str]:
    """Project Asset/EntityMetadataUpdated into MetaVersion lineage.

    Only workflow writes participate in the run-graph: the deterministic join
    is ``created_by_run_id == node_run_id``. Human writes
    (``created_by``) project nothing here.
    """
    tenant_id = detail["tenant_id"]
    created_by_run_id = detail.get("created_by_run_id")
    if not created_by_run_id:
        return []
    # A run id the scope owner could NOT verify is a caller's claim, not a
    # NodeRun. Projecting it minted a NodeRun vertex and GENERATED/prompt edges
    # for "anything" a grant-holding user typed. ``None`` (writers that predate
    # the flag) keeps the old behaviour; an explicit ``False`` projects nothing.
    if detail.get("provenance_verified") is False:
        return []

    scope = detail.get("scope", "")
    resource_id = _meta_version_resource(detail)
    namespace = detail.get("namespace", "")
    meta_version = detail.get("meta_version")
    if not (scope and resource_id and namespace and meta_version is not None):
        return []

    mv_vid = meta_version_vertex_id(scope, resource_id, namespace, meta_version)
    mv_props: dict[str, Any] = {
        "id": mv_vid,
        "scope": scope,
        "resource_id": resource_id,
        "namespace": namespace,
        "meta_version": meta_version,
    }
    for field in ("grain", "alias", "compliance_status", "at", "asset_id"):
        if detail.get(field):
            mv_props[field] = detail[field]
    if detail.get("confidence") is not None:
        mv_props["confidence"] = detail["confidence"]

    if detail.get("execution_id"):
        mv_props["execution_id"] = detail["execution_id"]

    run_vid = node_run_vertex_id(created_by_run_id)
    queries = [
        merge_vertex("MetaVersion", mv_props, tenant_id),
        merge_vertex("NodeRun", {"id": run_vid, "node_run_id": created_by_run_id}, tenant_id),
        _merge_edge(run_vid, mv_vid, "GENERATED", tenant_id),
    ]
    # The ONE provenance stamp: the calls the VALUE came from (often a different run
    # than the writer — the call ran hops upstream — which is why the edges hang
    # off the MetaVersion and not only off the writing NodeRun), what it was
    # derived from, and the writer snapshots as properties.
    stamp = detail.get("provenance")
    mv_props.update(_stamp_props(stamp))
    queries[0] = merge_vertex("MetaVersion", mv_props, tenant_id)
    queries += _provenance_queries(mv_vid, stamp, tenant_id)
    return queries


def project_alias_updated(detail: dict[str, Any]) -> list[str]:
    """Project MetadataAliasUpdated — record the alias on the MetaVersion."""
    tenant_id = detail["tenant_id"]
    scope = detail.get("scope", "")
    resource_id = _meta_version_resource(detail)
    namespace = detail.get("namespace", "")
    to_version = detail.get("to_version")
    if not (scope and resource_id and namespace and to_version is not None):
        return []

    mv_vid = meta_version_vertex_id(scope, resource_id, namespace, to_version)
    props: dict[str, Any] = {
        "id": mv_vid,
        "scope": scope,
        "resource_id": resource_id,
        "namespace": namespace,
        "meta_version": to_version,
    }
    if detail.get("alias"):
        props["alias"] = detail["alias"]
    if detail.get("action"):
        props["alias_action"] = detail["action"]
    return [merge_vertex("MetaVersion", props, tenant_id)]


def project_representation_registered(detail: dict[str, Any]) -> list[str]:
    """Project a ``RepresentationRegistered`` event.

    Derives ``Asset -HAS_REPRESENTATION-> Representation``,
    ``Representation -HAS_COMPONENT-> Component`` per component,
    ``Representation -PRODUCED_BY-> NodeRun`` + ``NodeRun -GENERATED->
    Representation`` (join ``produced_by.nodeRunId == node_run_id``), and
    ``-DERIVED_FROM->`` when ``derived_from`` is set.
    """
    tenant_id = detail["tenant_id"]
    representation_id = detail["representation_id"]
    asset_id = detail.get("asset_id")

    rep_vid = representation_vertex_id(representation_id)
    rep_props: dict[str, Any] = {
        "id": rep_vid,
        "representation_id": representation_id,
    }
    if asset_id:
        rep_props["asset_id"] = asset_id
    purposes = detail.get("purposes")
    if isinstance(purposes, list) and purposes:
        rep_props["purposes"] = purposes
    for field in ("structure", "created_at"):
        if detail.get(field):
            rep_props[field] = detail[field]
    if detail.get("version") is not None:
        rep_props["version"] = detail["version"]

    queries = [merge_vertex("Representation", rep_props, tenant_id)]

    if asset_id:
        queries.append(merge_vertex("Asset", {"id": asset_id}, tenant_id))
        queries.append(_merge_edge(asset_id, rep_vid, "HAS_REPRESENTATION", tenant_id))

    # Components arrive as self-describing records ``{component_id, kind, format}``.
    # The previous ``component_ids`` field was never populated by any publisher, so
    # this projection produced no edges at all; the records also let the Component
    # vertex carry kind/format instead of being an id with no properties.
    for component in detail.get("components") or []:
        if not isinstance(component, dict):
            continue
        component_id = component.get("component_id")
        if not component_id:
            continue
        comp_props: dict[str, Any] = {"id": component_id}
        for prop in ("kind", "format"):
            if component.get(prop):
                comp_props[prop] = component[prop]
        queries.append(merge_vertex("Component", comp_props, tenant_id))
        queries.append(_merge_edge(rep_vid, component_id, "HAS_COMPONENT", tenant_id))

    produced_by = detail.get("produced_by") or {}
    # The generative producer arrives one of two ways. A publisher that knows it was a
    # model invocation says so on ``produced_by``. The registration core cannot: for a
    # saved generation ``produced_by`` is the CONNECTOR run that registered the object,
    # which is true, so it carries the model separately on ``generated_by`` derived from
    # the object tags. Both mean the same thing here.
    generated = detail.get("generated_by") or {}
    if not generated and produced_by.get("kind") == "model_invocation":
        generated = produced_by
    if generated.get("jobId"):
        # Media the agent generated has no NodeRun and no pipeline run, so before
        # this branch it projected no producer at all and the provenance read
        # returned an answer indistinguishable from missing data.
        #
        # Same shape as the NodeRun case on purpose — ``PRODUCED_BY`` outbound and
        # ``GENERATED`` inbound — so the one-hop provenance read reaches the
        # producer by the same traversal regardless of which kind it was. A
        # different edge label would make every reader branch.
        job_id = generated["jobId"]
        invocation_vid = model_invocation_vertex_id(job_id)
        invocation_props: dict[str, Any] = {"id": invocation_vid, "job_id": job_id}
        for event_key, prop in (
            ("provider", "provider"),
            ("modelId", "model_id"),
            ("invocationType", "invocation_type"),
            # The prompt IS the provenance for generated media: the input was not
            # another asset, it was an instruction, and without it the lineage says
            # "a model made this" with no way to see what from.
            ("prompt", "prompt"),
            ("startedAt", "started_at"),
            ("completedAt", "completed_at"),
        ):
            if generated.get(event_key):
                invocation_props[prop] = generated[event_key]
        queries.append(merge_vertex("ModelInvocation", invocation_props, tenant_id))
        queries.append(_merge_edge(rep_vid, invocation_vid, "PRODUCED_BY", tenant_id))
        queries.append(_merge_edge(invocation_vid, rep_vid, "GENERATED", tenant_id))

        # The model itself, shared across every invocation of it. Versionless:
        # a provider model id is the whole identity a generation carries, and
        # inventing a version would key a vertex on something not observed.
        model_id = generated.get("modelId")
        if model_id:
            model_vid = model_version_vertex_id(model_id, generated.get("provider") or "unknown")
            queries.append(
                merge_vertex(
                    "ModelVersion",
                    {"id": model_vid, "model_id": model_id},
                    tenant_id,
                )
            )
            queries.append(_merge_edge(invocation_vid, model_vid, "USED_MODEL", tenant_id))

        # What it was made FROM, when the save transformed an existing asset. The
        # source assets and the derivation travel together in the tags, so a reader
        # holding one can rely on having the other.
        #
        # Every source earns its own edge: a derivative composited from two assets
        # consumed both, and projecting only the first would leave the second's
        # contribution invisible to a lineage read. `sourceAssetIds` is the list;
        # `sourceAssetId` is the primary source and is read as a fallback so
        # representations registered before several sources were expressible still
        # project.
        source_asset_ids = generated.get("sourceAssetIds")
        if not source_asset_ids:
            single = generated.get("sourceAssetId")
            source_asset_ids = [single] if single else []
        for source_asset_id in source_asset_ids:
            if not source_asset_id:
                continue
            queries.append(merge_vertex("Asset", {"id": source_asset_id}, tenant_id))
            queries.append(
                _merge_edge(
                    invocation_vid,
                    source_asset_id,
                    "CONSUMED",
                    tenant_id,
                    properties={"derivation": generated["derivation"]}
                    if generated.get("derivation")
                    else None,
                )
            )

    if produced_by.get("kind") == "node_run" and produced_by.get("nodeRunId"):
        node_run_id = produced_by["nodeRunId"]
        run_vid = node_run_vertex_id(node_run_id)
        run_props: dict[str, Any] = {"id": run_vid, "node_run_id": node_run_id}
        if produced_by.get("nodeInstanceId"):
            run_props["node_instance_id"] = produced_by["nodeInstanceId"]
        if produced_by.get("nodeVersion"):
            run_props["node_version"] = produced_by["nodeVersion"]
        if produced_by.get("pipelineRunId"):
            run_props["pipeline_run_id"] = produced_by["pipelineRunId"]
        queries.append(merge_vertex("NodeRun", run_props, tenant_id))
        queries.append(_merge_edge(rep_vid, run_vid, "PRODUCED_BY", tenant_id))
        queries.append(_merge_edge(run_vid, rep_vid, "GENERATED", tenant_id))

        # Pipeline identity carried on produced_by → digest-keyed version +
        # PipelineRun context so a representation registered before any
        # NodeRun event still anchors into the run-graph.
        pipeline = produced_by.get("pipeline") or {}
        pipeline_id = pipeline.get("pipelineId")
        manifest_digest = pipeline.get("manifestDigest")
        pipeline_version_vid: str | None = None
        if pipeline_id and manifest_digest:
            pipeline_version_vid = pipeline_version_vertex_id(pipeline_id, manifest_digest)
            version_props: dict[str, Any] = {
                "id": pipeline_version_vid,
                "pipeline_id": pipeline_id,
                "manifest_digest": manifest_digest,
            }
            if pipeline.get("pipelineVersion") is not None:
                version_props["pipeline_version"] = str(pipeline["pipelineVersion"])
            if pipeline.get("draftId"):
                version_props["draft_id"] = pipeline["draftId"]
            queries.append(merge_vertex("PipelineVersion", version_props, tenant_id))
        if produced_by.get("pipelineRunId"):
            pipeline_run_vid = pipeline_run_vertex_id(produced_by["pipelineRunId"])
            queries.append(
                merge_vertex(
                    "PipelineRun",
                    {"id": pipeline_run_vid, "pipeline_run_id": produced_by["pipelineRunId"]},
                    tenant_id,
                )
            )
            if pipeline_version_vid:
                queries.append(
                    _merge_edge(pipeline_run_vid, pipeline_version_vid, "OF_PIPELINE", tenant_id)
                )
            queries.append(_merge_edge(pipeline_run_vid, run_vid, "HAS_STEP", tenant_id))

    derived_from = detail.get("derived_from") or {}
    if derived_from.get("representation_id"):
        source_vid = representation_vertex_id(derived_from["representation_id"])
        source_props: dict[str, Any] = {
            "id": source_vid,
            "representation_id": derived_from["representation_id"],
        }
        if derived_from.get("asset_id"):
            source_props["asset_id"] = derived_from["asset_id"]
        queries.append(merge_vertex("Representation", source_props, tenant_id))
        queries.append(_merge_edge(rep_vid, source_vid, "DERIVED_FROM", tenant_id))

    # The ONE provenance stamp, when the owner recorded one: its contributions
    # (the model that rendered or generated the media) and derivations, plus the
    # writer snapshots as properties.
    stamp = detail.get("provenance")
    if isinstance(stamp, dict):
        rep_props.update(_stamp_props(stamp))
        queries[0] = merge_vertex("Representation", rep_props, tenant_id)
        queries += _provenance_queries(rep_vid, stamp, tenant_id)

    return queries


def project_model_invoked(detail: dict[str, Any]) -> list[str]:
    """Project ``ModelInvoked`` (Models service) — the service's OWN record of a call.

    Materialises the ``ModelInvocation`` vertex from the service's ``generation``
    snapshot (prompt id/version/slug/name, model coordinate/name), so a writer's
    contribution and the service's record converge on one vertex keyed on the
    invocation id, and hangs it off the calling NodeRun when the caller said which
    (``callerContext.nodeRunId``). Cost is NOT projected: the ledger
    (DynamoDB → OpenSearch → Iceberg) is authoritative; the vertex carries only
    the invocation id to join on.
    """
    tenant_id = detail.get("tenantId") or detail.get("tenant_id")
    invocation_id = detail.get("invocationId") or detail.get("invocation_id")
    if not (tenant_id and invocation_id):
        return []
    generation = detail.get("generation") if isinstance(detail.get("generation"), dict) else {}
    model = generation.get("model") if isinstance(generation.get("model"), dict) else None
    if model is None:
        provider = detail.get("provider") or "unknown"
        provider_model_id = detail.get("providerModelId") or detail.get("logicalModelId")
        if not provider_model_id:
            return []
        model = {
            "kind": "model",
            "id": str(detail.get("logicalModelId") or provider_model_id),
            "coordinate": f"{provider}/{provider_model_id}",
            "nameAtWrite": "",
        }
    contribution: dict[str, Any] = {
        "role": "invocation",
        "invocationId": str(invocation_id),
        "model": model,
        "assurance": "asserted",
    }
    if isinstance(generation.get("prompt"), dict):
        contribution["prompt"] = generation["prompt"]
    for key in ("invokedAt", "enforcementMode"):
        if generation.get(key):
            contribution[key] = generation[key]
    if not contribution.get("invokedAt") and detail.get("timestamp"):
        contribution["invokedAt"] = detail["timestamp"]

    invocation_vid = model_invocation_vertex_id(str(invocation_id))
    props: dict[str, Any] = {"id": invocation_vid, "invocation_id": str(invocation_id)}
    if detail.get("invocationType"):
        props["invocation_type"] = detail["invocationType"]
    queries = [merge_vertex("ModelInvocation", props, tenant_id)]

    caller = detail.get("callerContext") if isinstance(detail.get("callerContext"), dict) else {}
    node_run_id = caller.get("nodeRunId")
    if node_run_id:
        run_vid = node_run_vertex_id(str(node_run_id))
        queries.append(
            merge_vertex("NodeRun", {"id": run_vid, "node_run_id": str(node_run_id)}, tenant_id)
        )
        queries += _contribution_queries(run_vid, contribution, tenant_id, subject_edge="INVOKED")
    else:
        # No calling run: still record the call's prompt and model (the
        # invocation's own USED_PROMPT / USED_MODEL edges) so a later contribution
        # that cites this invocation finds them already there.
        queries += _invocation_tool_queries(invocation_vid, contribution, tenant_id)
    return queries


def _invocation_tool_queries(
    invocation_vid: str, contribution: dict[str, Any], tenant_id: str
) -> list[str]:
    """The ModelInvocation's own USED_MODEL / USED_PROMPT edges, nothing else."""
    model = contribution.get("model") or {}
    coordinate = str(model.get("coordinate") or model.get("id") or "")
    if not coordinate:
        return []
    provider = coordinate.split("/", 1)[0] if "/" in coordinate else "unknown"
    model_vid = model_version_vertex_id(coordinate.split("/", 1)[-1], provider)
    queries = [
        merge_vertex(
            "ModelVersion",
            {"id": model_vid, **_snapshot_props(model, "model"), "provider": provider},
            tenant_id,
        ),
        _merge_edge(invocation_vid, model_vid, "USED_MODEL", tenant_id),
    ]
    prompt = contribution.get("prompt") if isinstance(contribution.get("prompt"), dict) else None
    if prompt and prompt.get("id") and prompt.get("version") is not None:
        prompt_vid = prompt_version_vertex_id(str(prompt["id"]), str(prompt["version"]))
        queries.append(
            merge_vertex(
                "PromptVersion", {"id": prompt_vid, **_snapshot_props(prompt, "prompt")}, tenant_id
            )
        )
        queries.append(_merge_edge(invocation_vid, prompt_vid, "USED_PROMPT", tenant_id))
    return queries


def project_embedding_set_ready(detail: dict[str, Any]) -> list[str]:
    """Project ``EmbeddingSetReady`` — a VectorSet, the one provenance-bearing unit of
    vectors. Vectors reference their set (``embedding_set_id``) and are never vertices.

    The set hangs off the representation it embedded (DERIVED_FROM) and, through
    its stamp, off the embedding model's invocation (CONTRIBUTED_BY) and the
    finalizing run (GENERATED, when the stamp names a verified writer run).
    """
    tenant_id = detail.get("tenant_id") or detail.get("tenantId")
    set_id = detail.get("embedding_set_id") or detail.get("embeddingSetId")
    if not (tenant_id and set_id):
        return []
    vid = f"vectorset:{set_id}"
    props: dict[str, Any] = {"id": vid, "embedding_set_id": str(set_id)}
    for key in (
        "asset_id",
        "representation_id",
        "status",
        "vector_count",
        "model_id",
        "model_version",
    ):
        if detail.get(key) not in (None, ""):
            props[key] = detail[key]
    stamp = detail.get("provenance")
    props.update(_stamp_props(stamp))
    queries = [merge_vertex("VectorSet", props, tenant_id)]
    if detail.get("asset_id"):
        queries.append(merge_vertex("Asset", {"id": str(detail["asset_id"])}, tenant_id))
        queries.append(_merge_edge(str(detail["asset_id"]), vid, "HAS_VECTOR_SET", tenant_id))
    writer = (stamp or {}).get("writerRun") if isinstance(stamp, dict) else None
    if isinstance(writer, dict) and writer.get("nodeRunId"):
        run_vid = node_run_vertex_id(str(writer["nodeRunId"]))
        queries.append(
            merge_vertex(
                "NodeRun", {"id": run_vid, "node_run_id": str(writer["nodeRunId"])}, tenant_id
            )
        )
        queries.append(_merge_edge(run_vid, vid, "GENERATED", tenant_id))
    queries += _provenance_queries(vid, stamp, tenant_id)
    return queries


def project_entity_created(detail: dict[str, Any]) -> list[str]:
    """Project an EntityCreated stamp: the Entity vertex's CONTRIBUTED_BY calls.

    The GraphSyncWorker owns the ``Entity`` vertex (name, type, aliases); this
    projector only hangs the ONE provenance stamp off it — the writer snapshots
    as properties and an edge per model call whose output named the entity, each
    with the prompt and model as they were called when written. An entity made
    by hand, or by a run that recorded no stamp, projects nothing here. The
    vertex MERGE on id alone is what lets the two consumers arrive in any order.
    """
    tenant_id = detail["tenant_id"]
    entity_id = detail.get("entity_id") or ""
    stamp = detail.get("provenance")
    if not entity_id or not isinstance(stamp, dict):
        return []
    props: dict[str, Any] = {"id": entity_id, **_stamp_props(stamp)}
    queries = [merge_vertex("Entity", props, tenant_id)]
    writer_run = stamp.get("writerRun") if isinstance(stamp.get("writerRun"), dict) else None
    node_run_id = (writer_run or {}).get("nodeRunId")
    if node_run_id:
        run_vid = node_run_vertex_id(str(node_run_id))
        queries.append(
            merge_vertex("NodeRun", {"id": run_vid, "node_run_id": str(node_run_id)}, tenant_id)
        )
        queries.append(_merge_edge(run_vid, entity_id, "GENERATED", tenant_id))
    queries += _provenance_queries(entity_id, stamp, tenant_id)
    return queries
