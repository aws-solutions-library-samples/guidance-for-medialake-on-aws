"""Dataclasses describing the node middleware execution contract.

This module defines the four pure-data types every node handler works with:

* :class:`NodeContext` — injected into every handler invocation.  Carries
  identity (pipeline/execution/tenant/node/instance/version), correlation
  metadata, resolved configuration, and a set of utility helpers wired up
  by the :func:`node_middleware.decorator.node_handler` decorator.
* :class:`NodeInput` — the input passed to the handler after the middleware
  has read ``input.json`` from S3.
* :class:`NodeOutput` — the structured return value for a handler.  The
  middleware translates this into ``output.json`` / ``metadata.json`` /
  ``artifacts/*`` under the execution prefix.
* :class:`NodeError` — the structured error contract surfaced on SFN
  ``Catch`` routes.

The :class:`NodeContext` helpers are typed as :class:`~typing.Any` to keep
this module dependency-light; the decorator is responsible for populating
them with concrete instances of :class:`~medialake_node_core.assets.AssetAccessor`,
:class:`~medialake_node_core.s3_helpers.S3Helpers`, and friends.

Behaviour:

* ``NodeContext`` is the structural contract exposed to
  handlers and carries every identity and helper field the middleware is
  required to inject.
* ``NodeOutput`` separates handler ``data`` from on-disk
  ``artifacts``, matching the S3 payload protocol.
* ``NodeContext`` exposes ``data_bucket`` and
  ``execution_prefix`` so callers never build S3 keys by hand.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from medialake_node_core.provenance import contribution_from_result, normalize_contribution

__all__ = [
    "NodeContext",
    "NodeError",
    "NodeInput",
    "NodeOutput",
]


def _default_meter() -> Any:
    """A usable :class:`CostMeter` for a context built outside the decorator.

    Imported lazily so this module stays import-cheap, which the rest of the
    file depends on. A real meter rather than ``None`` means a handler calling
    ``ctx.cost.record(...)`` under test exercises the same code path it will in
    production instead of raising ``AttributeError`` on ``None``.
    """
    from medialake_node_core.metering import CostMeter

    return CostMeter()


@dataclass
class NodeInput:
    """The deserialised payload a handler receives from the middleware.

    Attributes:
        data: The node-author-visible data dict loaded from ``input.json``.
        source_instance_id: The ``instance_id`` of the upstream node that
            produced this payload, or ``"trigger"`` when the payload comes
            directly from the pipeline trigger worker.
        source_handle: The upstream node's output handle that fed this
            input.  Empty string when unknown.
        artifacts: Mapping of logical artifact name to S3 URI of any
            large or binary attachments accompanying the payload.
    """

    data: dict[str, Any] = field(default_factory=dict)
    source_instance_id: str = ""
    source_handle: str = ""
    artifacts: dict[str, str] = field(default_factory=dict)
    # Fan-in (wave-based execution): upstream alias -> that upstream's NodeInput.
    # Populated by the middleware from ``context.input_sources`` when a node has
    # multiple inbound edges; empty for single-input nodes. ``data`` always mirrors
    # the PRIMARY inbound edge (``input_sources[0]``), so existing single-input
    # handlers are unaffected. Reach a specific upstream by its alias here, not
    # by relying on which edge is primary.
    inputs: dict[str, NodeInput] = field(default_factory=dict)
    # Prompt/model attribution the upstream envelope carried (``generation``):
    # which model calls produced this payload, and how many steps back. Written
    # and propagated by the middleware; see ``generation_attribution``.
    generation: list[dict[str, Any]] = field(default_factory=list)
    generation_truncated: bool = False


@dataclass
class NodeOutput:
    """The structured return value for a node handler.

    Attributes:
        data: The JSON-serialisable payload to persist as ``output.json``
            and forward to downstream nodes as ``data``.
        artifacts: Either ``bytes`` blobs (uploaded by the middleware
            under ``artifacts/{name}``) or already-uploaded S3 URIs
            (recorded verbatim on the output record).
        status: Execution status.  Defaults to ``"completed"``.  ``"failed"``
            fails the run exactly as raising :class:`NodePermanentError` with
            ``error`` as the message would; ``"skipped"`` completes it.
        error: The failure message when ``status`` is ``"failed"``.
        routing_key: Optional bounded control scalar surfaced into the SFN
            slim response as ``routed_to``.  Must match
            ``^[a-z0-9_-]{1,64}$``; the decorator validates this and raises
            a non-retryable error when the value is invalid.  When
            ``None`` (the default) the slim response is byte-for-byte
            unchanged from today.
        map_control: Optional bounded Map control block (map-items prepare
            phase only).  Surfaced into the SFN slim
            response so the compiled Map state can iterate a bare index
            array: ``{chunk_indexes: [int], map_run_id: str,
            manifest_uri: str, chunk_count: int}``.  The decorator bounds
            and validates it (indexes ≤ 5000 ints); item/ref payloads never
            transit SFN state.
    """

    data: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, Any] = field(default_factory=dict)
    status: str = "completed"
    error: str | None = None
    routing_key: str | None = None
    map_control: dict[str, Any] | None = None


@dataclass
class NodeError:
    """Structured error returned to the SFN ``Catch`` block.

    Attributes:
        code: Stable error code (defaults to the raised exception class
            name).  SFN ``Catch`` routes may match on this field.
        message: Human-readable description.
        retryable: ``True`` if the error is transient and a SFN
            ``Retry`` block should re-run the state.
    """

    code: str
    message: str
    retryable: bool = False


@dataclass
class NodeContext:
    """Execution context injected into every node handler.

    Identity fields mirror the SFN ``context`` block.  Helper fields
    (``assets``, ``s3``, ``time``, ``events``, ``http``, ``logger``) are
    typed as :class:`~typing.Any` so this module stays import-cheap;
    :func:`node_middleware.decorator.node_handler` populates them with
    real instances before the handler runs.

    Attributes:
        pipeline_id: Owning pipeline id.
        pipeline_name: The pipeline's name, from the start input. Never empty
            in a real run.
        triggered_by: User id of the person who started the run; ``""`` when
            no person did (an event, a schedule, a parent pipeline).
        execution_id: Current Step Functions execution id (the
            pipeline-run grain of the lineage graph).
        execution_arn: Full ARN of the current SFN execution (from
            ``$$.Execution.Id``). A DIFFERENT fact from :attr:`execution_id`
            and not derivable from it — the ARN also needs the state-machine
            name, which a node does not otherwise know. Present so a node can
            read its own execution (``pipeline-usage-tracking`` prices the run
            from ``GetExecutionHistory``). Empty string for a direct/manual
            invocation with no ASL.
        node_run_id: Minted **per invocation** by the middleware — the
            NodeRun grain of the lineage graph. Anything this run
            writes joins back via ``created_by_run_id == node_run_id``.
            Empty string when the context was built outside the decorator.
        correlation_id: Cross-pipeline trace id.
        tenant_id: Tenant owning the pipeline.
        node_id: Node *type* (e.g. ``"send-email"``).
        instance_id: Unique instance of this node in the pipeline graph.
        version: Node version (e.g. ``"2.0.0"``).
        log_group: CloudWatch log group this invocation writes to.
        log_stream: CloudWatch log stream for this invocation.
        lambda_request_id: Lambda request id of this invocation.
        document_uris: Documents this run persisted, keyed by role.
        artifact_records: Output artifacts with their content types/sizes.
        step_name: The SFN **state name** this node compiled to (from
            ``$$.State.Name``). This is the identity the execution step
            projection is keyed by, so every NodeRun event carries it —
            without it the step-I/O ingest consumer cannot locate the step
            row and the run's log/artifact coordinates are never persisted.
            Empty string only for a direct/manual invocation with no ASL.
        redrive_epoch: SFN execution redrive count (``0`` on a first run,
            from ``$$.Execution.RedriveCount``). This is the ``attempt``
            discriminator the step rows are keyed by — distinct
            from :attr:`retry_attempt`, which counts in-state SFN retries.
        retry_attempt: SFN retry counter (``0`` on first attempt).
        parent_pipeline_id: Pipeline that triggered this one, if chained.
        parent_execution_id: Parent pipeline execution id, if chained.
        root_execution_id: Execution id of the run at the top of the chain
            (a top-level run's own id; ``None`` only outside a deployed run).
        config: Fully-resolved config dict with ``{{secrets.X}}``
            placeholders substituted in-memory.
        assets: :class:`~medialake_node_core.assets.AssetAccessor` instance.
        s3: :class:`~medialake_node_core.s3_helpers.S3Helpers` instance.
        time: :class:`~medialake_node_core.time_helpers.TimeHelpers` instance.
        events: :class:`~medialake_node_core.events.EventPublisher` instance.
        http: :class:`~medialake_node_core.http_client.HttpClient` instance.
        logger: Structured logger (Powertools or stdlib) with
            correlation keys injected.
        data_bucket: Pipeline data bucket the execution prefix lives in.
        execution_prefix: ``executions/{tenant}/{pipeline}/{execution}/``
            — convenience prefix for the current execution.
    """

    pipeline_id: str
    execution_id: str
    correlation_id: str
    tenant_id: str
    node_id: str
    instance_id: str
    version: str
    pipeline_name: str = ""
    triggered_by: str = ""
    step_name: str = ""
    execution_arn: str = ""
    redrive_epoch: int = 0
    retry_attempt: int = 0

    # ------------------------------------------------------------------
    # Observability coordinates — WHERE this run's evidence lives.
    #
    # The middleware reports these on its NodeRun events so the step row
    # becomes self-describing: a reader never has to reverse-engineer a log
    # group from a deploy manifest (which only works for Lambda-backed nodes)
    # or guess a document key from a naming convention.
    # ------------------------------------------------------------------

    #: CloudWatch log group this invocation writes to (e.g.
    #: ``/aws/lambda/{function}``). Empty when the runtime does not expose one.
    log_group: str = ""
    #: CloudWatch log stream for THIS invocation — lets a reader target the
    #: exact stream instead of scanning the whole group.
    log_stream: str = ""
    #: Lambda request id of this invocation (correlates with the REPORT line).
    lambda_request_id: str = ""
    #: Document URIs this run persisted, keyed by role (``input`` / ``output`` /
    #: ``metadata`` / ``config`` / ``error``). Populated by the middleware as it
    #: writes; reported on ``NodeRunCompleted`` so the step row records exactly
    #: which documents exist rather than the reader probing for all of them.
    document_uris: dict[str, str] = field(default_factory=dict)
    #: Output artifacts this run recorded, as
    #: ``{name, role, s3_uri, content_type?, size_bytes?}``. ``content_type`` is
    #: what makes the UI able to pick a viewer by what the artifact IS rather
    #: than guessing from a filename extension.
    artifact_records: list[dict[str, Any]] = field(default_factory=list)
    #: Model invocations this run made through the Models Service, as
    #: ``{prompt_id, prompt_version?, prompt_alias?, provider_id?, model_id?,
    #: enforcement_mode?}``. This is the prompt/model half of provenance: the
    #: step row already says WHICH node ran; this says which prompt version and
    #: which model produced what the node wrote. Recorded by the prompt-running
    #: nodes via :meth:`record_model_invocation`; reported on ``NodeRunCompleted``.
    model_invocations: list[dict[str, Any]] = field(default_factory=list)
    #: ``{resolved_secret_value: "secret://NAME"}`` for every secret substituted
    #: into :attr:`config`. Exists solely so the middleware can turn the
    #: resolved config back into reference form before persisting it. The values
    #: are already present in :attr:`config`, so this adds no exposure — but it
    #: MUST never be serialised, logged, or handed to a node handler.
    secret_redactions: dict[str, str] = field(default_factory=dict, repr=False)
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    root_execution_id: str | None = None

    #: The execution's SUBJECT asset ids, from the trigger envelope
    #: (``trigger-output/3``). This is the run's referent — WHAT the pipeline is
    #: running on — and it is stable for the whole execution regardless of which
    #: node is reading it or what any upstream node emitted.
    #:
    #: A node that needs the subject's BYTES must not use these ids to build a
    #: location: call :meth:`medialake_node_core.assets.AssetAccessor.resolve_subject`,
    #: which asks the Asset Service for a representation matching the node's
    #: declared ``accepts``. These ids exist for the cases that need the identity
    #: rather than the content — spawning a child run on the same subject,
    #: attributing a produced representation, or logging.
    subject_asset_ids: list[str] = field(default_factory=list)

    #: The run's subjects as the trigger worker stamped them — platform refs
    #: (``{"kind": "asset" | "asset_segment" | "entity", ...}`` plus optional
    #: ``extent`` / ``provenance`` / ``metadata``), in order.
    #: ``subject_asset_ids`` is the asset-bearing projection of this list; a node that
    #: needs the extent of an asset segment, or the lane versions pinned at start,
    #: reads it from :attr:`subject` (``subject.segment``, ``subject.pinned_versions``).
    subject_inputs: list[dict[str, Any]] = field(default_factory=list)

    #: The RESOLVED subject — the representation and components the middleware
    #: selected for this node from its manifest ``consumes.accepts``, typed
    #: :class:`medialake_node_core.assets.ResolvedSubject`.
    #:
    #: ``None`` when the node declares no subject requirement (``consumes`` absent, or
    #: ``consumes.subject == "none"``), and also when it declares ``optional`` and the
    #: subject could not be resolved — an optional requirement means "use it if you can
    #: get it", so a refusal yields ``None`` rather than failing the run.
    #:
    #: A node that declares ``required`` and reaches its handler is GUARANTEED a
    #: non-None value here — the middleware fails the run otherwise, so such handlers
    #: do not need to null-check what they declared.
    subject: Any = None

    #: Lineage identity — minted per invocation by the decorator.
    node_run_id: str = ""

    #: SFN task token — populated by the decorator ONLY when the node runs
    #: under the ``.waitForTaskToken`` integration (``execution_pattern:
    #: "task_token"``). Nodes adopting the external-async pattern pass this
    #: to :func:`medialake_node_core.async_jobs.submit_async_job` to park
    #: the step until the completion router resumes it. Empty string for
    #: synchronous nodes.
    task_token: str = ""

    #: Map/Reduce invocation coordinates — populated by
    #: the decorator from the compiled Map chain's payload. The map-items
    #: node's own Lambda reads ``invocation_phase`` (``"prepare"`` /
    #: ``"finalize"``); a processor iteration reads ``chunk_index`` +
    #: ``map_block`` ({map_run_id, manifest_uri, chunk_count}). All empty/None
    #: outside a Map chain.
    invocation_phase: str = ""
    chunk_index: int | None = None
    map_block: dict[str, Any] | None = None

    #: Holds any ``{{secrets.X}}`` values in resolved form, so it is left out of
    #: ``repr(ctx)`` — a node that logs its context must not log them.
    config: dict[str, Any] = field(default_factory=dict, repr=False)

    # Utilities — populated by the @node_handler decorator before user code runs.
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    #: :class:`~medialake_node_core.credentials.CredentialStore` — the API keys bound
    #: to this node's ``integration_reference`` fields::
    #:
    #:     cred = ctx.credentials.optional("europeanaIntegration")  # None if unbound
    #:
    #: Values are read lazily and are scrubbed from every log line, document and
    #: event the run writes.
    credentials: Any = field(default=None, repr=False)
    #: :class:`~medialake_node_core.external_http.ExternalHttp` — unsigned, SSRF-safe
    #: HTTPS for third-party APIs. The only client a credential may be sent through;
    #: ``ctx.http`` signs with AWS credentials and calls Media Lake services only.
    external_http: Any = field(default=None, repr=False)
    models: Any = None
    #: :class:`~medialake_node_core.state.StateStore` — the pipeline state store
    #: (``ctx.state.pipeline()`` / ``.step()`` / ``.execution()`` / ``.trigger()``).
    #: Present on every context; any call raises ``StateNotEnabled`` when the
    #: pipeline has no ``settings.state`` or the node declares no state.
    #: ``ctx.state.enabled`` is false then: a node whose state slots are all
    #: ``optional`` checks it and runs without state.
    state: Any = None
    logger: Any = None
    #: :class:`~medialake_node_core.metering.CostMeter`. A node that calls a
    #: metered service records what that service REPORTED it consumed::
    #:
    #:     ctx.cost.record("bedrock", "input-token", usage["inputTokens"],
    #:                     resource=model_id)
    #:
    #: Units only — never dollars. Pricing happens on the read path against a
    #: named, versioned price book, so a price correction reprices history
    #: instead of being frozen into the row. Compute usage is metered
    #: automatically by the middleware; this is for everything a node calls out
    #: to. Defaults to a real (unread) meter so a handler under test can call it
    #: without the decorator having run.
    cost: Any = field(default_factory=lambda: _default_meter())

    # Execution prefix helpers.
    data_bucket: str = ""
    execution_prefix: str = ""
    # Managed derived-media bucket (CloudFront-served proxies/thumbnails). Set
    # from the SFN context block; producers (e.g. the MediaConvert proxy nodes)
    # write here with a tenant-first key so the bytes are delivered via /media.
    derived_bucket: str = ""

    # Alias -> instance_id map for the pipeline's nodes (from the SFN context).
    # Lets ``node_output()`` resolve a human alias ({{nodes.<alias>.output.*}})
    # to the deterministic S3 key. Empty when the orchestrator didn't supply it
    # (single-input / legacy pipelines).
    alias_map: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Upstream output access — read ANY prior node's output within this
    # execution from the deterministic S3 key (no SFN-state threading).
    # ------------------------------------------------------------------

    def node_output(self, ref: str) -> dict[str, Any]:
        """Return a prior node's output ``data`` payload for this execution.

        ``ref`` is an upstream node **alias** (resolved via :attr:`alias_map`)
        or a raw ``instance_id``. Reads ``nodes/{instance_id}/output.json`` from
        the execution prefix and returns its ``data`` dict. Read-only — this is
        how a node reaches a non-immediate upstream (fan-in /
        ``{{nodes.<alias>.output.*}}``) without threading data through Step
        Functions state.

        Raises:
            RuntimeError: If the context was built without an ``s3`` helper.
        """
        if self.s3 is None:
            msg = "NodeContext.s3 is not configured; cannot read node output."
            raise RuntimeError(msg)
        instance_id = self.alias_map.get(ref, ref)
        envelope = self.s3.get_json(self.s3.node_output_uri(instance_id))
        return envelope.get("data", {}) if isinstance(envelope, dict) else {}

    # ------------------------------------------------------------------
    # Artifact helpers — thin wrappers over ``self.s3`` that build paths
    # from the execution prefix.  They exist so handlers never have to
    # manipulate S3 URIs by hand.
    # ------------------------------------------------------------------

    def save_artifact(
        self,
        name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Write an artifact under this node's ``artifacts/`` sub-prefix.

        Args:
            name: Artifact file name (e.g. ``"thumbnail.webp"``).
            data: Raw bytes to upload.
            content_type: MIME type set on the S3 object.

        Returns:
            The ``s3://`` URI the bytes were written to.

        Raises:
            RuntimeError: If the context was built without an ``s3``
                helper (e.g. during a unit test that supplies a stub).
        """
        if self.s3 is None:
            msg = "NodeContext.s3 is not configured; cannot save artifact."
            raise RuntimeError(msg)
        uri = self.get_artifact_uri(name)
        self.s3.put_bytes(uri, data, content_type)
        return uri

    def get_artifact_uri(self, name: str) -> str:
        """Return the canonical S3 URI for an artifact under this node.

        The URI is built from :attr:`data_bucket`, :attr:`execution_prefix`
        and :attr:`instance_id`.  No S3 call is made.

        Args:
            name: Artifact file name.

        Returns:
            An ``s3://bucket/executions/.../nodes/{instance}/artifacts/{name}`` URI.

        Raises:
            RuntimeError: If the context is missing ``data_bucket`` or
                ``execution_prefix``.
        """
        if not self.data_bucket or not self.execution_prefix:
            msg = "NodeContext requires data_bucket and execution_prefix to build artifact URIs."
            raise RuntimeError(msg)
        prefix = self.execution_prefix.rstrip("/")
        return f"s3://{self.data_bucket}/{prefix}/nodes/{self.instance_id}/artifacts/{name}"

    def record_model_invocation(
        self,
        *,
        role: str | None = None,
        invocation_id: str | None = None,
        prompt_id: str | None = None,
        prompt_version: str | int | None = None,
        prompt_alias: str | None = None,
        prompt_name: str | None = None,
        prompt_slug: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        model_name: str | None = None,
        enforcement_mode: str | None = None,
        invoked_at: str | None = None,
    ) -> dict[str, Any] | None:
        """Record one model invocation as a provenance **contribution**.

        Called by a node right after a Models Service call returns. Nothing here is a
        cost figure (that is ``metered_units``); this is attribution — what produced
        the output — in the shape of the provenance contract
        (``generationContribution``): the call's id, the model (by id and
        ``provider/model`` coordinate, with its display name as it was) and, when a
        prompt ran, the prompt (by id and version, with its slug and name as they
        were). A record naming no invocation or no model identifies nothing and is
        dropped. Returns the contribution, or ``None`` when dropped.

        Prefer :meth:`record_model_invocation_from_result`, which reads the Models
        service's own snapshot off the response and cannot mis-copy a field.
        """
        if not invocation_id or not model_id:
            return None
        raw: dict[str, Any] = {
            "role": role or self.node_id or "generation",
            "invocationId": invocation_id,
            "model": {
                "id": model_id,
                "coordinate": f"{provider_id}/{model_id}" if provider_id else model_id,
                "nameAtWrite": model_name or "",
            },
            "enforcementMode": enforcement_mode,
            "invokedAt": invoked_at,
            "hops": 0,
        }
        if prompt_id:
            raw["prompt"] = {
                "id": prompt_id,
                "version": prompt_version,
                "coordinate": prompt_slug,
                "nameAtWrite": prompt_name or "",
            }
        contribution = normalize_contribution(raw)
        if contribution is None:
            return None
        if prompt_alias and "prompt" in contribution:
            contribution["promptAlias"] = str(prompt_alias)
        self.model_invocations.append(contribution)
        return contribution

    def record_model_invocation_from_result(
        self,
        result: Any,
        *,
        role: str | None = None,
        prompt_id: str | None = None,
        prompt_alias: str | None = None,
    ) -> dict[str, Any] | None:
        """Record a contribution straight from a Models Service invoke/embed/job result.

        Reads the response's ``generation`` snapshot — what was called, as it was at
        that moment, written by the Models service itself — so every node records the
        same fields the same way and no name is ever looked up again. ``role`` says
        what the call contributed (``segmentation``, ``on-screen-text``,
        ``embedding``); it defaults to the node type. Returns the contribution, or
        ``None`` when the result carries nothing to attribute.
        """
        contribution = contribution_from_result(
            result,
            role=role or self.node_id or "generation",
            prompt_id=prompt_id,
            prompt_alias=prompt_alias,
        )
        if contribution is None:
            return None
        self.model_invocations.append(contribution)
        return contribution
