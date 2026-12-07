"""Trigger event pattern builders — pure Python, no AWS imports.

Builds EventBridge event patterns from trigger node configurations.
Each builder returns a dict conforming to the EventBridge event pattern schema.

All patterns include ``tenant_id`` in the ``detail`` filter for tenant isolation.
"""

from __future__ import annotations

from typing import Any

#: Every node type that is a trigger, keyed by ``node_type`` rather than by the
#: node's ``category`` field.
#:
#: **A trigger's ``category`` cannot be trusted.** The canvas serializer defaults
#: it to ``"flow"`` (``category: n.data.category ?? 'flow'``), so every
#: canvas-authored pipeline stores its trigger as ``category="flow"`` while the
#: seeded platform templates hard-code ``"trigger"`` in their bodies. Both shapes
#: are live in the same account, so any code that decides "is this a trigger?"
#: from ``category`` alone is right for seeded pipelines and wrong for
#: user-authored ones.
#:
#: Keep in step with the pattern-builder dispatch in the deploy worker.
#: ``schedule-trigger`` has no pattern builder (it uses ``schedule_expression``)
#: but is still a trigger for every other purpose, which is exactly the kind of
#: omission a shared set prevents.
TRIGGER_NODE_TYPES: frozenset[str] = frozenset(
    {
        "agent-trigger",
        "asset-conditions-trigger",
        "batch-settled-trigger",
        "connector-event-trigger",
        "connector-ingest-trigger",
        "manual-trigger",
        "metadata-trigger",
        "pipeline-event-trigger",
        "representation-registered-trigger",
        "schedule-trigger",
        "service-event-trigger",
        "webhook-trigger",
    }
)


def is_trigger_node(node: Any) -> bool:
    """Whether ``node`` is a trigger — by ``node_type`` as well as by ``category``.

    The one predicate for "is this a trigger?" over a persisted node: a canvas-authored
    trigger carries ``category="flow"`` (see :data:`TRIGGER_NODE_TYPES`), so a
    category-only test is wrong for every pipeline built in the canvas.
    """
    if str(getattr(node, "node_type", "") or "") in TRIGGER_NODE_TYPES:
        return True
    return str(getattr(node, "category", "") or "") == "trigger"


def build_manual_trigger_pattern(tenant_id: str, pipeline_id: str) -> dict:
    """Build EventBridge pattern for manual trigger.

    Matches ``PipelineTriggerRequested`` events filtered by pipeline_id.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        pipeline_id: Pipeline identifier (must be non-empty).

    Returns:
        Valid EventBridge event pattern dict with tenant_id and pipeline_id
        in the detail filter.
    """
    return {
        "source": ["media-lake.pipelines"],
        "detail-type": ["PipelineTriggerRequested"],
        "detail": {
            "tenant_id": [tenant_id],
            "pipeline_id": [pipeline_id],
        },
    }


def build_agent_trigger_pattern(tenant_id: str, pipeline_id: str) -> dict:
    """Build EventBridge pattern for the agent-trigger node.

    Matches ``AgentTriggerRequested`` events (emitted when the interface agent
    launches a pipeline on an asset) filtered by tenant_id + pipeline_id. Same
    shape as the manual trigger — the run-path filter (allowedTeams/allowedUsers
    or tenant-level pipelines:execute fallback) is enforced before the event is
    ever enqueued, so the rule itself only needs tenant/pipeline scoping.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        pipeline_id: Pipeline identifier (must be non-empty).

    Returns:
        Valid EventBridge event pattern dict.
    """
    return {
        "source": ["media-lake.pipelines"],
        "detail-type": ["AgentTriggerRequested"],
        "detail": {
            "tenant_id": [tenant_id],
            "pipeline_id": [pipeline_id],
        },
    }


#: Connector events a connector-ingest-trigger can start runs on (``ingest_events``).
#: ``ObjectIngested`` is the default and the only one before 1.1.0 of the node.
CONNECTOR_INGEST_EVENTS = ("ObjectIngested", "ObjectIngestStarted", "ObjectIngestCompleted")


def _ingest_events(config: dict) -> list[str]:
    """The connector events the trigger selects, validated, in canonical order."""
    raw = config.get("ingest_events") or ["ObjectIngested"]
    if isinstance(raw, str):
        raw = [raw]
    unknown = sorted({str(e) for e in raw} - set(CONNECTOR_INGEST_EVENTS))
    if unknown:
        raise ValueError(
            f"connector-ingest-trigger: unknown ingest_events {unknown}; "
            f"expected any of {list(CONNECTOR_INGEST_EVENTS)}"
        )
    chosen = {str(e) for e in raw}
    return [e for e in CONNECTOR_INGEST_EVENTS if e in chosen]


def build_connector_ingest_pattern(tenant_id: str, config: dict) -> dict:
    """Build EventBridge pattern for connector-ingest-trigger.

    Matches ``ObjectIngested`` events from ``media-lake.connectors`` by default.
    ``ingest_events`` (node 1.2.0) selects any of ``ObjectIngested``,
    ``ObjectIngestStarted`` (an object registered from the first part of its
    multipart upload, before the upload completes) and ``ObjectIngestCompleted``
    (that upload completing).

    Selecting ``ObjectIngestStarted`` together with ``ObjectIngested`` means "start as
    early as possible, once per object": the run starts on Started for a multipart
    upload and on ObjectIngested for everything else. The ObjectIngested that
    completes such an upload carries ``ingest_phase: finalized`` and is excluded, or
    the same object would start a second run. Events from connectors older than
    3.8.0 carry no ``ingest_phase`` and still match.
    Optional filters (connectors, asset_types, asset_sub_types,
    exclude_asset_sub_types) are only included when the corresponding config
    values are non-empty.

    ``exclude_asset_sub_types`` is the negative form of ``asset_sub_types`` —
    an EventBridge ``anything-but`` on ``detail.asset_sub_type``. It exists so
    a broad trigger can step aside for a format a sibling pipeline owns: the
    default video pipeline excludes ``r3d`` because MediaConvert cannot read
    REDCODE and the red-raw-video-pipeline (which includes ``r3d``) handles it.
    When both an include list and an exclude list are given the include list
    is applied minus the excluded values, since EventBridge cannot express an
    exact-match list and an ``anything-but`` on one key at the same time.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        config: Trigger configuration dict. May contain:
            - ``connectors``: list of connector IDs
            - ``asset_types``: list of asset type strings
            - ``asset_sub_types``: list of asset sub-type strings
            - ``exclude_asset_sub_types``: list of asset sub-type strings to skip
            - ``versions``: ``all`` (default) or ``first_only``

    Returns:
        Valid EventBridge event pattern dict.
    """
    events = _ingest_events(config)
    pattern: dict = {
        "source": ["media-lake.connectors"],
        "detail-type": events,
        "detail": {
            "tenant_id": [tenant_id],
            # Defense in depth: an ObjectIngested without
            # asset_id can only produce a guaranteed-failure execution — the
            # first content node dies with "Missing or unresolved asset_id".
            # Connector >= 3.0.1 no longer emits asset-less events (quarantine /
            # no_op / rejected copies are suppressed at the source), but older
            # deployed connector versions still do, so the rule itself refuses
            # them and no execution ever starts.
            "asset_id": [{"exists": True}],
        },
    }

    if config.get("connectors"):
        pattern["detail"]["connector_id"] = config["connectors"]

    if config.get("asset_types"):
        pattern["detail"]["asset_type"] = config["asset_types"]

    # Asset versions: ``versions: first_only`` runs only when an object first
    # becomes an asset. The default (``all``) also runs on each new version, so outputs
    # describe the current bytes. A connector that publishes no ``decision`` (before
    # 3.6.0) cannot be told apart, so ``first_only`` also accepts an event without one.
    # ``upload_finalized`` is the completion of a multipart upload whose asset was minted
    # at its first part (S3 connector first-part intake): the asset's first
    # ingestable moment, so ``first_only`` must match it too.
    if str(config.get("versions") or "all") == "first_only":
        pattern["detail"]["decision"] = [
            "new_asset",
            "independent",
            "duplicate_linked",
            "upload_finalized",
            {"exists": False},
        ]

    excluded = [str(v) for v in (config.get("exclude_asset_sub_types") or []) if v]
    if config.get("asset_sub_types"):
        included = [v for v in config["asset_sub_types"] if str(v) not in excluded]
        if not included:
            raise ValueError(
                "connector-ingest-trigger: every value in asset_sub_types is also in "
                "exclude_asset_sub_types, so the rule could never match"
            )
        pattern["detail"]["asset_sub_type"] = included
    elif excluded:
        pattern["detail"]["asset_sub_type"] = [{"anything-but": excluded}]

    decodable = str(config.get("decodable_from_start") or "any")
    if decodable not in ("any", "only", "exclude"):
        raise ValueError(
            f"connector-ingest-trigger: decodable_from_start must be any, only or exclude, "
            f"not {decodable!r}"
        )
    if decodable == "only":
        pattern["detail"]["decodable_from_start"] = [True]
    elif decodable == "exclude":
        # "false, or not there": every event other than ObjectIngestStarted lacks the
        # field, and EventBridge rejects `anything-but` with a boolean (live: PutRule
        # failed "Unrecognized match type"), so the flag's other value is matched instead.
        pattern["detail"].setdefault("$or", [])
        exclusion = [
            {"decodable_from_start": [False]},
            {"decodable_from_start": [{"exists": False}]},
        ]
        if pattern["detail"]["$or"]:
            # Two OR groups at one level cannot share the single `$or` key; nest them.
            pattern["detail"]["$or"] = [
                {**a, **b} for a in pattern["detail"]["$or"] for b in exclusion
            ]
        else:
            pattern["detail"]["$or"] = exclusion

    if "ObjectIngestStarted" in events and "ObjectIngested" in events:
        # Once per object (see the docstring). ``$or`` because the field is absent on
        # older connectors' events, which an anything-but would not match.
        phase = [
            {"ingest_phase": ["started", "ingested"]},
            {"ingest_phase": [{"exists": False}]},
        ]
        existing = pattern["detail"].get("$or") or []
        # Combine with an earlier OR group (decodable_from_start: exclude) as the cross
        # product, since a pattern level holds one `$or`.
        pattern["detail"]["$or"] = (
            [{**a, **b} for a in existing for b in phase] if existing else phase
        )

    return pattern


def build_representation_registered_pattern(tenant_id: str, config: dict) -> dict:
    """Build EventBridge pattern for representation-registered-trigger.

    Matches ``RepresentationRegistered`` events from ``media-lake.assets`` and
    fires a downstream pipeline when a workflow registers a representation of a
    selected type — e.g. a previous pipeline registers ``proxy/viewing`` and this
    trigger launches a pipeline that consumes that proxy.

    The selected representation types are matched against the event's ``purposes``
    array. EventBridge array matching succeeds when ANY configured value is present
    in the event's ``purposes`` list, so a trigger configured for
    ``["proxy/viewing"]`` fires for a representation registered with
    ``purposes: ["proxy/viewing", "proxy/editing"]``. Purposes are the closed
    ``type/subtype`` vocabulary (see ``assets/domain/purposes.py``); the node UI
    renders them as a dropdown.

    Deliberately scoped to ``RepresentationRegistered`` and NOT
    ``RepresentationSuperseded``: a version bump of an existing proxy is not the
    same event as a proxy first appearing, and conflating them would re-fire the
    downstream pipeline on every re-encode. A separate opt-in could add supersede
    later; defaulting to it would surprise every author.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        config: Trigger configuration dict. May contain:
            - ``representation_types``: list of ``type/subtype`` purpose strings
              (the dropdown selection). Empty/absent means "any representation".

    Returns:
        Valid EventBridge event pattern dict.
    """
    pattern: dict = {
        "source": ["media-lake.assets"],
        "detail-type": ["RepresentationRegistered"],
        "detail": {
            "tenant_id": [tenant_id],
            # An event without asset_id cannot resolve to a runnable asset; refuse
            # it at the rule so no guaranteed-failure execution ever starts (same
            # defense-in-depth as build_connector_ingest_pattern).
            "asset_id": [{"exists": True}],
        },
    }

    # Filter on the representation type(s) the author selected. Matching against the
    # `purposes` array means the trigger fires when the registered representation
    # carries ANY of the selected purposes.
    if config.get("representation_types"):
        pattern["detail"]["purposes"] = config["representation_types"]

    return pattern


def build_connector_event_pattern(tenant_id: str, config: dict) -> dict:
    """Build EventBridge pattern for connector-event-trigger.

    Matches connector lifecycle events from ``media-lake.connectors``.
    The ``event_types`` config field determines the detail-type filter.
    Optional ``connectors`` and ``detail_filter`` narrow the match further.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        config: Trigger configuration dict. Must contain:
            - ``event_types``: list of event type strings (required)
          May contain:
            - ``connectors``: list of connector IDs
            - ``detail_filter``: dict of additional detail filters

    Returns:
        Valid EventBridge event pattern dict.
    """
    pattern: dict = {
        "source": ["media-lake.connectors"],
        "detail-type": config.get("event_types", []),
        "detail": {
            "tenant_id": [tenant_id],
        },
    }

    if config.get("connectors"):
        pattern["detail"]["connector_id"] = config["connectors"]

    detail_filter = config.get("detail_filter")
    if detail_filter and isinstance(detail_filter, dict):
        for key, value in detail_filter.items():
            # Never allow overriding tenant_id via detail_filter
            if key != "tenant_id":
                pattern["detail"][key] = value

    return pattern


def build_service_event_pattern(tenant_id: str, config: dict) -> dict:
    """Build EventBridge pattern for service-event-trigger.

    Matches events from a specific Media Lake service. The ``service``
    config field determines the source, and ``event_types`` determines
    the detail-type filter.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        config: Trigger configuration dict. Must contain:
            - ``service``: EventBridge source string (e.g. "media-lake.assets")
            - ``event_types``: list of event type strings

    Returns:
        Valid EventBridge event pattern dict.
    """
    pattern: dict = {
        "source": [config.get("service", "")],
        "detail-type": config.get("event_types", []),
        "detail": {
            "tenant_id": [tenant_id],
        },
    }

    detail_filter = config.get("detail_filter")
    if detail_filter and isinstance(detail_filter, dict):
        for key, value in detail_filter.items():
            if key != "tenant_id":
                pattern["detail"][key] = value

    return pattern


def build_pipeline_event_pattern(tenant_id: str, config: dict) -> dict:
    """Build EventBridge pattern for pipeline-event-trigger.

    Matches pipeline execution events from ``media-lake.pipelines``,
    filtered by a specific ``source_pipeline_id`` and ``event_type``.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        config: Trigger configuration dict. Must contain:
            - ``source_pipeline_id``: pipeline ID to monitor
            - ``event_type``: single event type string

    Returns:
        Valid EventBridge event pattern dict.
    """
    return {
        "source": ["media-lake.pipelines"],
        "detail-type": [config.get("event_type", "")],
        "detail": {
            "tenant_id": [tenant_id],
            "pipeline_id": [config.get("source_pipeline_id", "")],
        },
    }


def build_batch_settled_pattern(tenant_id: str, config: dict) -> dict:
    """Build EventBridge pattern for batch-settled-trigger.

    Matches ``BatchSettled`` from ``media-lake.pipelines`` for this tenant, narrowed
    by the batch kinds, source pipelines and settlement states the node selects.
    An empty selector means "any": EventBridge has no "match everything" value for a
    field, so the key is left out of the pattern.
    """
    detail: dict[str, Any] = {"tenant_id": [tenant_id]}
    kinds = [str(k) for k in (config.get("batch_kinds") or []) if k]
    if kinds:
        detail["kind"] = kinds
    states = [str(k) for k in (config.get("states") or []) if k]
    if states:
        detail["state"] = states
    sources = [str(p) for p in (config.get("source_pipelines") or []) if p]
    if sources:
        detail["batch_source"] = {"pipeline_id": sources}
    purposes = [str(p) for p in (config.get("produced_purposes") or []) if p]
    if purposes:
        # EventBridge matches an array field when ANY element matches, and a nested
        # path inside an array of objects likewise: this selects batches whose runs
        # produced at least one representation carrying one of these purposes.
        detail["produced"] = {"purposes": purposes}
    try:
        min_members = int(config.get("min_members") or 1)
    except (TypeError, ValueError):
        min_members = 1
    if min_members > 1:
        # EventBridge numeric matching on the batch's member count: a single-asset
        # action never starts a pipeline that only makes sense for a set.
        detail["counts"] = {"total": [{"numeric": [">=", min_members]}]}
    return {
        "source": ["media-lake.pipelines"],
        "detail-type": ["BatchSettled"],
        "detail": detail,
    }


#: EventBridge source and detail-type the webhooks domain publishes for every
#: verified inbound request. Mirrors ``webhooks.domain.events`` — kept as literals here
#: so the pipelines domain does not import another domain's code.
WEBHOOK_EVENT_SOURCE = "media-lake.webhooks"
WEBHOOK_RECEIVED_DETAIL_TYPE = "WebhookReceived"


def build_webhook_trigger_pattern(
    tenant_id: str, pipeline_id: str, trigger_instance_id: str, config: dict
) -> dict:
    """Build EventBridge pattern for webhook-trigger.

    Each webhook-trigger node owns exactly one endpoint, and the webhooks domain stamps
    the endpoint's target — ``pipeline_id`` and ``trigger_instance_id`` — onto every
    ``WebhookReceived`` it publishes from the endpoint record, never from the request.
    Matching on that target (rather than on an endpoint id) keeps endpoint identity out
    of the pipeline definition, so clones and exports carry no endpoint, and rotating or
    re-minting an endpoint needs no redeploy.

    ``detail_filter`` narrows on the endpoint's MAPPED fields (``detail.fields``), not
    the raw body: the body is stored in S3 and never rides the event. Nesting the filter
    under ``fields`` also means it cannot reach ``tenant_id`` or the target keys.

    Args:
        tenant_id: Tenant identifier (must be non-empty).
        pipeline_id: Pipeline identifier (must be non-empty).
        trigger_instance_id: The webhook-trigger node's instance id.
        config: Trigger configuration. May contain ``detail_filter`` (dict).

    Returns:
        Valid EventBridge event pattern dict.

    Raises:
        ValueError: ``detail_filter`` is present but not an object.
    """
    if not trigger_instance_id:
        raise ValueError("webhook-trigger needs its node instance id")
    pattern: dict = {
        "source": [WEBHOOK_EVENT_SOURCE],
        "detail-type": [WEBHOOK_RECEIVED_DETAIL_TYPE],
        "detail": {
            "tenant_id": [tenant_id],
            "kind": ["trigger"],
            "pipeline_id": [pipeline_id],
            "trigger_instance_id": [trigger_instance_id],
        },
    }
    detail_filter = config.get("detail_filter")
    if detail_filter not in (None, {}):
        if not isinstance(detail_filter, dict):
            raise ValueError("detail_filter must be an object")
        pattern["detail"]["fields"] = detail_filter
    return pattern


def build_metadata_trigger_patterns(tenant_id: str, config: dict) -> list[tuple[str, dict]]:
    """The one EventBridge rule of a ``metadata-trigger``: production alias moves of
    its namespace. Compiled through the same :class:`TriggerSpec` the worker uses."""
    from domain.trigger_conditions import TriggerSpec, metadata_trigger_config  # noqa: PLC0415

    spec = TriggerSpec.from_config("_pattern_", metadata_trigger_config(config))
    return spec.event_patterns(tenant_id)


def build_asset_conditions_patterns(tenant_id: str, config: dict) -> list[tuple[str, dict]]:
    """One EventBridge pattern PER CONDITION for an ``asset-conditions-trigger``.

    Returns ``[(condition_id, pattern), ...]``. Each condition needs its own rule
    because the two kinds match different sources of truth (representation events
    vs metadata events) whose filterable fields do not overlap; a single rule with
    both detail-types would have to drop the filters and match every asset event.

    Delegates to :class:`domain.trigger_conditions.TriggerSpec` so the deployed
    rule and the worker's in-process ``Condition.matches`` are the same semantics.
    ``trigger_instance_id`` is irrelevant to the pattern and passed as a
    placeholder.
    """
    from domain.trigger_conditions import TriggerSpec  # noqa: PLC0415

    spec = TriggerSpec.from_config("_pattern_", config)
    return spec.event_patterns(tenant_id)
