"""Parse and validate ``settings.state`` (spec pipeline-state-live-entities).

The API takes the block as the author wrote it (camelCase in template bodies and
the canvas, snake_case when read back from storage), so it arrives as a raw dict
and is checked here rather than by a request model: every problem is reported as
``PIPE_049`` with the field it is about, alongside the graph's other validation
codes, instead of as a 400 that hides the rest.

Unknown fields are refused, which is also what keeps the later cross-pipeline
fields (``exports``, ``reads``) out until that phase builds them.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.trigger_envelope import OriginKind

from .models import PipelineStateSettings, StateScopeSettings
from .state_group import GroupKeyTemplateError, parse_template
from .state_keys import (
    INLINE_THRESHOLD_BYTES,
    MAX_PARTITIONS,
    SCOPE_EXECUTION,
    SCOPE_PIPELINE,
    SCOPE_STEP,
    STATE_SCOPES,
)

#: Default object expiration of the pipeline data bucket
#: (``PipelineDataBucket.EXPIRATION_DAYS``), used when the deployment does not say.
DEFAULT_DATA_EXPIRATION_DAYS = 90
#: Margin between a scope's TTL and the bucket expiration for a scope that may
#: overflow to S3 ("Lifecycle"): clock and scheduling skew.
OVERFLOW_TTL_MARGIN_DAYS = 7

MAX_EPOCH = 10_000
MIN_TTL_DAYS, MAX_TTL_DAYS = 1, 1_095
MIN_DOCUMENT_BYTES, MAX_DOCUMENT_BYTES = 1024, 16 * 1024 * 1024

#: ``(ttl_days, max_document_bytes)`` of a scope listed without values.
SCOPE_DEFAULTS: dict[str, tuple[int, int]] = {
    SCOPE_PIPELINE: (30, 4 * 1024 * 1024),
    SCOPE_STEP: (30, 4 * 1024 * 1024),
    SCOPE_EXECUTION: (2, 1024 * 1024),
}

_FIELDS = {
    "epoch": "epoch",
    "partitions": "partitions",
    "groupKey": "group_key",
    "group_key": "group_key",
    "groupKeyByOrigin": "group_key_by_origin",
    "group_key_by_origin": "group_key_by_origin",
    "singleFlight": "single_flight",
    "single_flight": "single_flight",
    "coalesce": "coalesce",
    "coalesce_event_types": "coalesce_event_types",
    # The stored block as GET /pipelines/{id} returns it (camelCase), so a client can
    # send a fetched pipeline straight back. Without it every save of a coalescing
    # pipeline from its own GET was refused (PIPE_049).
    "coalesceEventTypes": "coalesce_event_types",
    "scopes": "scopes",
}
_SCOPE_FIELDS = {
    "ttlDays": "ttl_days",
    "ttl_days": "ttl_days",
    "maxDocumentBytes": "max_document_bytes",
    "max_document_bytes": "max_document_bytes",
}
_ORIGIN_KINDS = frozenset(k.value for k in OriginKind)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def parse_state_settings(
    raw: Any,
    *,
    data_expiration_days: int = DEFAULT_DATA_EXPIRATION_DAYS,
) -> tuple[PipelineStateSettings | None, list[str]]:
    """``(settings, problems)``. ``settings`` is ``None`` when ``raw`` is absent or invalid.

    ``data_expiration_days`` is the pipeline data bucket's object expiration
    (``PIPELINE_DATA_EXPIRATION_DAYS``): a scope whose TTL outlives it minus 7 days
    must stay inline (``maxDocumentBytes`` at most 128 KiB), because an overflow
    object cannot outlive the bucket's lifecycle.
    """
    if raw is None:
        return None, []
    if isinstance(raw, PipelineStateSettings):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        return None, ["settings.state must be an object"]
    problems: list[str] = []
    values: dict[str, Any] = {}
    for key, value in raw.items():
        field = _FIELDS.get(key)
        if field is None:
            problems.append(f"settings.state.{key} is not a known field")
            continue
        values[field] = value

    epoch = values.get("epoch", 1)
    if _int(epoch) is None or not 1 <= epoch <= MAX_EPOCH:
        problems.append(f"settings.state.epoch must be an integer from 1 to {MAX_EPOCH}")
    partitions = values.get("partitions", 1)
    if _int(partitions) is None or not 1 <= partitions <= MAX_PARTITIONS:
        problems.append(f"settings.state.partitions must be an integer from 1 to {MAX_PARTITIONS}")

    group_key = values.get("group_key")
    if group_key is not None:
        problems.extend(_template_problems("settings.state.groupKey", group_key))
    by_origin = values.get("group_key_by_origin") or {}
    if not isinstance(by_origin, dict):
        problems.append("settings.state.groupKeyByOrigin must be an object")
        by_origin = {}
    for kind, template in by_origin.items():
        if kind not in _ORIGIN_KINDS:
            problems.append(
                f"settings.state.groupKeyByOrigin.{kind} is not a start origin kind "
                f"(one of {', '.join(sorted(_ORIGIN_KINDS))})"
            )
        elif template is not None:
            problems.extend(_template_problems(f"settings.state.groupKeyByOrigin.{kind}", template))

    single_flight = values.get("single_flight", False)
    if not isinstance(single_flight, bool):
        problems.append("settings.state.singleFlight must be true or false")

    coalesce_types, coalesce_problems = _parse_coalesce(values)
    problems.extend(coalesce_problems)
    if coalesce_types and single_flight is not True:
        problems.append("settings.state.coalesce needs settings.state.singleFlight: true")

    scopes, scope_problems = _parse_scopes(
        values.get("scopes", {}), data_expiration_days=data_expiration_days
    )
    problems.extend(scope_problems)
    if problems:
        return None, problems
    return (
        PipelineStateSettings(
            epoch=epoch,
            partitions=partitions,
            group_key=group_key,
            group_key_by_origin=dict(by_origin),
            single_flight=single_flight,
            coalesce_event_types=coalesce_types,
            scopes=scopes,
        ),
        [],
    )


def _parse_coalesce(values: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``settings.state.coalesce`` → ``(event types, problems)``.

    The authored shape is ``{"eventTypes": [detail-type, ...]}``; a stored
    (already parsed) block carries ``coalesce_event_types`` as the list.
    """
    where = "settings.state.coalesce.eventTypes"
    if "coalesce_event_types" in values:
        raw_types = values["coalesce_event_types"]
        if not raw_types:
            # A stored block with no coalesce carries the field's empty default.
            return [], []
    else:
        block = values.get("coalesce")
        if block is None:
            return [], []
        if not isinstance(block, dict):
            return [], ["settings.state.coalesce must be an object"]
        unknown = sorted(set(block) - {"eventTypes", "event_types"})
        if unknown:
            return [], [f"settings.state.coalesce.{unknown[0]} is not a known field"]
        raw_types = block.get("eventTypes", block.get("event_types"))
    if not isinstance(raw_types, list) or not raw_types:
        return [], [f"{where} must be a non-empty list of event types"]
    if any(not isinstance(t, str) or not t.strip() for t in raw_types):
        return [], [f"{where} must hold non-empty strings"]
    return list(dict.fromkeys(t.strip() for t in raw_types)), []


def _template_problems(where: str, template: Any) -> list[str]:
    if not isinstance(template, str):
        return [f"{where} must be a string"]
    try:
        parse_template(template)
    except GroupKeyTemplateError as exc:
        return [f"{where}: {exc}"]
    return []


def _parse_scopes(
    raw: Any, *, data_expiration_days: int
) -> tuple[dict[str, StateScopeSettings], list[str]]:
    if not isinstance(raw, dict):
        return {}, ["settings.state.scopes must be an object"]
    problems: list[str] = []
    scopes: dict[str, StateScopeSettings] = {}
    overflow_ttl_limit = data_expiration_days - OVERFLOW_TTL_MARGIN_DAYS
    for scope, body in raw.items():
        where = f"settings.state.scopes.{scope}"
        if scope not in STATE_SCOPES:
            problems.append(
                f"{where} is not a state scope (one of {', '.join(STATE_SCOPES)}; the trigger "
                "scope needs no entry)"
            )
            continue
        body = body if body is not None else {}
        if not isinstance(body, dict):
            problems.append(f"{where} must be an object")
            continue
        values: dict[str, Any] = {}
        for key, value in body.items():
            field = _SCOPE_FIELDS.get(key)
            if field is None:
                problems.append(f"{where}.{key} is not a known field")
                continue
            values[field] = value
        default_ttl, default_bytes = SCOPE_DEFAULTS[scope]
        ttl = values.get("ttl_days", default_ttl)
        size = values.get("max_document_bytes", default_bytes)
        if _int(ttl) is None or not MIN_TTL_DAYS <= ttl <= MAX_TTL_DAYS:
            problems.append(f"{where}.ttlDays must be an integer from 1 to {MAX_TTL_DAYS}")
            continue
        if _int(size) is None or not MIN_DOCUMENT_BYTES <= size <= MAX_DOCUMENT_BYTES:
            problems.append(
                f"{where}.maxDocumentBytes must be an integer from {MIN_DOCUMENT_BYTES} "
                f"to {MAX_DOCUMENT_BYTES}"
            )
            continue
        if ttl > overflow_ttl_limit and size > INLINE_THRESHOLD_BYTES:
            problems.append(
                f"{where}: ttlDays {ttl} outlives the pipeline data bucket's object expiration "
                f"({data_expiration_days} days) minus {OVERFLOW_TTL_MARGIN_DAYS}, so its "
                f"documents must stay inline: set maxDocumentBytes to at most "
                f"{INLINE_THRESHOLD_BYTES}, or ttlDays to at most {overflow_ttl_limit}"
            )
            continue
        scopes[scope] = StateScopeSettings(ttl_days=ttl, max_document_bytes=size)
    return scopes, problems


def upgrade_problems(
    new: PipelineStateSettings | None,
    *,
    deployed_epoch: int,
    deployed_partitions: int,
) -> list[str]:
    """Problems with moving the deployed state to ``new``.

    ``deployed_epoch`` / ``deployed_partitions`` come from the resource manifest;
    0 means the deployed version had no state, and anything goes.
    """
    if new is None or deployed_epoch <= 0:
        return []
    problems: list[str] = []
    if new.epoch < deployed_epoch:
        problems.append(
            f"settings.state.epoch {new.epoch} is lower than the deployed epoch "
            f"{deployed_epoch}; an epoch can only be raised"
        )
    if new.partitions != deployed_partitions and new.epoch <= deployed_epoch:
        problems.append(
            f"settings.state.partitions changes from {deployed_partitions} to "
            f"{new.partitions} without raising epoch: changing the shard count moves every "
            "group, so it is allowed only together with an epoch raise (which resets state)"
        )
    return problems


# ---------------------------------------------------------------------------
# What the compiler bakes into each state node's context
# ---------------------------------------------------------------------------

_DAY_SECONDS = 86_400


def compile_state_context(
    state: PipelineStateSettings,
    *,
    table: str,
    tenant_id: str,
    pipeline_id: str,
    overflow_bucket: str,
    timeout_seconds: int | None,
    test: bool = False,
) -> dict[str, Any]:
    """The pipeline half of a state node's compiled ``state`` block.

    ``tenant_id`` and ``pipeline_id`` compiled here are the ONLY source of key
    values: the middleware never builds a key from the run's ``tenant_id`` and
    refuses every call when the two differ. ``ns`` is ``e{epoch}``, or
    ``t{epoch}`` for a test run, whose scopes are also capped at one day.
    The execution scope lives at least as long as the run plus a day.
    """
    from .state_keys import namespace, overflow_prefix  # noqa: PLC0415

    scopes: dict[str, dict[str, int]] = {}
    for scope, limits in state.scopes.items():
        ttl_days = limits.ttl_days
        if scope == SCOPE_EXECUTION and timeout_seconds:
            ttl_days = max(ttl_days, -(-int(timeout_seconds) // _DAY_SECONDS) + 1)
        if test:
            ttl_days = 1
        scopes[scope] = {"ttl_days": ttl_days, "max_bytes": limits.max_document_bytes}
    return {
        "table": table,
        "tenant_id": tenant_id,
        "pipeline_id": pipeline_id,
        "partitions": state.partitions,
        "grouped": state.grouped,
        "ns": namespace(state.epoch, test=test),
        "scopes": scopes,
        "overflow_bucket": overflow_bucket,
        "overflow_prefix": overflow_prefix(tenant_id, pipeline_id),
    }


def compile_node_state(
    context: dict[str, Any],
    declaration: dict[str, Any],
    state_documents: Any = None,
) -> dict[str, Any]:
    """One node's full ``state`` block: the pipeline context plus its declaration.

    Slots are mapped to document names through the node's ``state_documents``
    (default: the slot name), so the middleware addresses documents by slot only.
    An ``optional`` slot is left out when the pipeline does not enable the pipeline
    scope, so the node sees no such slot rather than a refused one.
    """
    mapping = state_documents if isinstance(state_documents, dict) else {}
    pipeline_scope = SCOPE_PIPELINE in (context.get("scopes") or {})
    block: dict[str, Any] = dict(context)
    block["slots"] = {
        str(slot["slot"]): {
            "name": str(mapping.get(slot["slot"]) or slot["slot"]),
            "access": str(slot.get("access") or "read"),
            "sensitive": bool(slot.get("sensitive", False)),
        }
        for slot in declaration.get("pipeline") or []
        if isinstance(slot, dict)
        and slot.get("slot")
        and (pipeline_scope or not slot.get("optional"))
    }
    step = declaration.get("step")
    if isinstance(step, dict):
        block["step"] = {
            "access": str(step.get("access") or "read"),
            "schema_version": int(step.get("schema_version") or 1),
            "sensitive": bool(step.get("sensitive", False)),
        }
    execution = declaration.get("execution")
    if isinstance(execution, dict):
        block["execution"] = {"access": str(execution.get("access") or "read")}
    if declaration.get("trigger"):
        block["trigger"] = {"access": "read"}
    return block


def node_block_keeps_state(block: dict[str, Any]) -> bool:
    """Whether a compiled node block still uses any scope.

    ``False`` when every declared slot was optional and left out: the compiler then
    gives the node no ``state`` block at all, and ``ctx.state.enabled`` is false.
    """
    return bool(
        block.get("slots") or block.get("step") or block.get("execution") or block.get("trigger")
    )
