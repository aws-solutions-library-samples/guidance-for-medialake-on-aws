"""What a batch's downstream pipelines will do on the creator's behalf — pure.

When a user starts a run group, a ``batch-settled-trigger`` pipeline may later run
on everything the group produced AS THAT USER (``request-download`` zips on their
behalf, for instance). The authorizer re-checks the user's scopes at that step, so
a user who lacks ``assets:download`` would see the batch settle and the download
fail several minutes later. This module lets the run-group API say so at trigger
time instead: it finds the downstream pipelines that would react to this
pipeline's batches and the permissions their nodes act with, so the start can be
refused with a clear message, before anything is created.

Two tables are the whole knowledge here:

* :data:`NODE_ACTOR_PERMISSIONS` — the permission each node type exercises on the
  initiator's behalf. Only nodes that act as the user belong here; a node acting
  as the service (registering a representation, say) does not.
* :func:`downstream_pipelines_for` — which deployed pipelines have a
  ``batch-settled-trigger`` that would match this pipeline's batches: an empty
  ``source_pipelines`` matches every pipeline, a non-empty one must name it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from shared_utilities.permissions import permission_granted

__all__ = [
    "BATCH_SETTLED_TRIGGER",
    "NODE_ACTOR_PERMISSIONS",
    "downstream_pipelines_for",
    "missing_actor_permissions",
    "produced_purposes_of",
    "required_actor_permissions",
]

BATCH_SETTLED_TRIGGER = "batch-settled-trigger"

#: node type → permissions the node exercises on the initiating user's behalf.
NODE_ACTOR_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "request-download": ("assets:download",),
}


def _nodes(pipeline: Any) -> list[Any]:
    configuration = getattr(pipeline, "configuration", None)
    return list(getattr(configuration, "nodes", None) or [])


def _trigger_nodes(pipeline: Any, node_type: str) -> list[Any]:
    return [n for n in _nodes(pipeline) if getattr(n, "node_type", "") == node_type]


def required_actor_permissions(pipeline: Any) -> set[str]:
    """Permissions the pipeline's nodes exercise as the initiator."""
    required: set[str] = set()
    for node in _nodes(pipeline):
        required.update(NODE_ACTOR_PERMISSIONS.get(getattr(node, "node_type", ""), ()))
    return required


#: Purposes the shipped registering nodes write, read off their configuration. A
#: pipeline whose nodes register none of what a downstream selects on cannot start it.
_MEDIACONVERT_BUILTIN_PURPOSES = ("proxy/viewing", "stem/audio", "still/filmstrip")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, str) and v]
    return []


def produced_purposes_of(pipeline: Any) -> set[str]:
    """Representation purposes this pipeline's nodes can register, from their configs.

    Mirrors what each node writes: ``register-renditions`` its ``purpose`` (default
    ``proxy/reframe``), ``representation-register`` its ``outputPurposes`` and
    ``addPurposes``, ``mediaconvert-submit`` its built-in kinds unless registration is
    off. A ``{{…}}`` reference cannot be known here and is read as "any purpose".
    """
    purposes: set[str] = set()
    for node in _nodes(pipeline):
        node_type = getattr(node, "node_type", "")
        config = getattr(node, "configuration", None) or {}
        if node_type == "register-renditions":
            raw = config.get("purpose", "proxy/reframe")
            if isinstance(raw, str) and "{{" in raw:
                return {"*"}
            purposes.update(_strings(raw) or ["proxy/reframe"])
        elif node_type == "representation-register":
            for key in ("outputPurposes", "addPurposes"):
                raw = config.get(key)
                if isinstance(raw, str) and "{{" in raw:
                    return {"*"}
                purposes.update(_strings(raw))
        elif node_type == "mediaconvert-submit" and config.get("register_outputs", True):
            purposes.update(_MEDIACONVERT_BUILTIN_PURPOSES)
    return purposes


def _batch_trigger_matches(
    trigger_node: Any, source_pipeline_id: str, source_pipeline: Any | None = None
) -> bool:
    config = getattr(trigger_node, "configuration", None) or {}
    sources = [str(p) for p in (config.get("source_pipelines") or []) if p]
    kinds = [str(k) for k in (config.get("batch_kinds") or []) if k]
    if kinds and "run_group" not in kinds:
        return False
    if sources and source_pipeline_id not in sources:
        return False
    wanted = {str(p) for p in (config.get("produced_purposes") or []) if p}
    if wanted and source_pipeline is not None:
        # The trigger's rule selects on what the batch produced. A pipeline that
        # registers none of those purposes never produces a matching batch, so the
        # downstream does not apply to it — and neither does its permission.
        made = produced_purposes_of(source_pipeline)
        if "*" not in made and not (made & wanted):
            return False
    return True


def downstream_pipelines_for(
    source_pipeline_id: str, pipelines: Iterable[Any], source_pipeline: Any | None = None
) -> list[Any]:
    """Deployed pipelines whose batch-settled-trigger would react to this pipeline's batches.

    ``source_pipeline`` (the pipeline being started) lets a trigger that selects on
    produced purposes be matched against what this pipeline can actually register.
    """
    out: list[Any] = []
    for candidate in pipelines:
        status = getattr(candidate, "status", None)
        if str(getattr(status, "value", status) or "") != "deployed":
            continue
        triggers = _trigger_nodes(candidate, BATCH_SETTLED_TRIGGER)
        if any(_batch_trigger_matches(t, source_pipeline_id, source_pipeline) for t in triggers):
            out.append(candidate)
    return out


def missing_actor_permissions(
    granted: Iterable[str], downstream: Iterable[Any]
) -> list[tuple[str, str]]:
    """``(pipeline_name, permission)`` pairs the creator lacks for the downstream pipelines.

    Uses the platform's one permission matcher, so wildcard grants (``*:*``,
    ``assets:*``) satisfy a requirement the way they do everywhere else.
    """
    granted_set = set(granted)
    missing: list[tuple[str, str]] = []
    for pipeline in downstream:
        name = str(getattr(pipeline, "name", "") or getattr(pipeline, "pipeline_id", ""))
        for permission in sorted(required_actor_permissions(pipeline)):
            if not permission_granted(granted_set, permission):
                missing.append((name, permission))
    return missing
