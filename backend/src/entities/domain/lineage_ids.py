"""Deterministic lineage vertex-id derivation — pure Python, no AWS imports.

The entities lineage projector upserts run-graph vertices with
deterministic ids derived from the run identifiers carried on the
contract-library lineage events. Because ids are pure functions
of event fields, re-delivery of an event MERGEs onto the same vertex — a
no-op, never a duplicate — and the provenance read can key the
graph without any synchronous read-backs to source services.

Id scheme (one namespace prefix per vertex class):

- ``run:{node_run_id}``                       → NodeRun
- ``pipelinerun:{pipeline_run_id}``           → PipelineRun
- ``pipeline:{pipelineId}:{manifestDigest}``  → PipelineVersion (keyed on the
  authoritative manifest digest so vertices survive draft sweeps)
- ``nodeversion:{node_id}:{node_version}``    → NodeVersion (shared, get-or-create)
- ``rep:{representation_id}``                 → Representation
- ``metaversion:{scope}:{resource_id}:{namespace}:{meta_version}`` → MetaVersion
- ``model:{model_id}:{version}``              → ModelVersion (shared)
- ``prompt:{prompt_id}:{version}``            → PromptVersion (shared)
- ``modelinvocation:{job_id}``                → ModelInvocation (media generation)

Asset / Component vertices are keyed by their plain domain ids — those are
projected by the GraphSyncWorker from AssetCreated/ComponentCreated and the
lineage projector only references them.
"""

from __future__ import annotations

REPRESENTATION_ID_PREFIX = "rep:"


def node_run_vertex_id(node_run_id: str) -> str:
    """Deterministic NodeRun vertex id."""
    return f"run:{node_run_id}"


def model_invocation_vertex_id(job_id: str) -> str:
    """Deterministic ModelInvocation vertex id.

    Keyed on the Models Service job id, which is already the durable handle for an
    invocation: it survives the artifact, carries the cost row, and is what a
    caller has in hand. Minting a separate lineage id would create a second
    identity for one event and nothing to join them on.
    """
    return f"modelinvocation:{job_id}"


def pipeline_run_vertex_id(pipeline_run_id: str) -> str:
    """Deterministic PipelineRun vertex id."""
    return f"pipelinerun:{pipeline_run_id}"


def pipeline_version_vertex_id(pipeline_id: str, manifest_digest: str) -> str:
    """Deterministic PipelineVersion vertex id (digest-keyed, survives draft sweeps)."""
    return f"pipeline:{pipeline_id}:{manifest_digest}"


def node_version_vertex_id(node_id: str, node_version: str) -> str:
    """Deterministic shared NodeVersion vertex id."""
    return f"nodeversion:{node_id}:{node_version}"


def representation_vertex_id(representation_id: str) -> str:
    """Deterministic Representation vertex id."""
    return f"{REPRESENTATION_ID_PREFIX}{representation_id}"


def representation_id_from_vertex(vertex_id: str) -> str:
    """Inverse of :func:`representation_vertex_id` (tolerates unprefixed ids)."""
    if vertex_id.startswith(REPRESENTATION_ID_PREFIX):
        return vertex_id[len(REPRESENTATION_ID_PREFIX) :]
    return vertex_id


def meta_version_vertex_id(scope: str, resource_id: str, namespace: str, meta_version: int) -> str:
    """Deterministic MetaVersion vertex id."""
    return f"metaversion:{scope}:{resource_id}:{namespace}:{meta_version}"


def model_version_vertex_id(model_id: str, version: str) -> str:
    """Deterministic shared ModelVersion vertex id."""
    return f"model:{model_id}:{version}"


def inline_prompt_vertex_id(content_id: str) -> str:
    """Deterministic InlinePrompt vertex id — the prompt's ``sha256:<hex>`` content id."""
    return f"inlineprompt:{content_id}"


def agent_run_vertex_id(invocation_id: str) -> str:
    """Deterministic AgentRun vertex id (the Agents service's invocation id)."""
    return f"agentrun:{invocation_id}"


def agent_vertex_id(agent_id: str) -> str:
    """Deterministic Agent vertex id."""
    return f"agent:{agent_id}"


def prompt_version_vertex_id(prompt_id: str, version: str) -> str:
    """Deterministic shared PromptVersion vertex id."""
    return f"prompt:{prompt_id}:{version}"


def edge_id(from_vertex_id: str, label: str, to_vertex_id: str) -> str:
    """Deterministic edge id so edge MERGEs are re-delivery-safe too."""
    return f"{from_vertex_id}|{label}|{to_vertex_id}"
