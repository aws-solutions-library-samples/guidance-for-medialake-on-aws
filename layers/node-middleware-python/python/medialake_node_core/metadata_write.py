"""Versioned metadata-write client (metadata-write exclusivity).

Calls the scope owners' versioned write paths (namespace in the BODY — the
E1 route shape; there is exactly one metadata write route per scope owner)::

    PATCH /v1/assets/{id}/metadata                          (Asset, grain=whole)
    PATCH /v1/assets/{id}/segments/{segId}/metadata          (Asset, grain=segment)
    PATCH /v1/entities/{id}/metadata                         (Entity scope)

carrying ``{namespace, value, confidence, complianceStatus, createdByRunId,
writeModeOverride?, generatedBy?}``. Segment writes carry the same attribution
as ``producedBy.generatedBy``. ``generatedBy`` is the prompt/model attribution
of an AI-produced value — build it with
:func:`medialake_node_core.generation_attribution.resolve_generated_by`, which
reads the standard shapes an AI node emits and the writer's own recorded calls. The scope owner — never this client, never the
middleware — resolves the namespace config, validates, applies the gate, and
verifies the true execution mode from the run record; the response is always
``{metaVersion, alias}``.

**EXCLUSIVITY:** importing or using this module from any node other
than ``update-asset-metadata`` and ``update-entity-metadata`` FAILS the
packaging lint (``extensions/nodes/tests/test_metadata_write_exclusivity.py``).
Every metadata mutation in any pipeline must be visible in the DAG as one of
those two nodes.
"""

from __future__ import annotations

from typing import Any

from medialake_node_core.errors import NodeTransientError
from medialake_node_core.generation_attribution import to_wire_generated_by
from medialake_node_core.provenance import normalize_contribution

__all__ = [
    "NAMESPACE_REFUSAL_CODES",
    "MetadataWriteClient",
    "MetadataWriteRejected",
    "MetadataWriteUnavailable",
]

#: Error codes of the namespace rule's three 422 refusals: no block claims the namespace, the
#: block has no usable major, or the block is a per-file (``representation``) namespace that an
#: asset-level write may not name. They say nothing about the VALUE, so ``fail_on_invalid: false``
#: never absorbs them.
NAMESPACE_REFUSAL_CODES = frozenset(
    {
        "METADATA_NAMESPACE_NOT_GOVERNED",
        "METADATA_NAMESPACE_NO_USABLE_MAJOR",
        "METADATA_NAMESPACE_WRONG_SCOPE",
    }
)


def _clean_contributions(contributions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Contract-shaped contributions only; anything that names no call is dropped."""
    return [c for c in (normalize_contribution(x) for x in contributions or []) if c is not None]


class MetadataWriteRejected(Exception):  # noqa: N818 — matches PurposeForbidden's naming style
    """Raised when the scope owner rejects the write with the 422 contract.

    Attributes:
        validation_errors: Per-field error dicts from the scope owner's
            ``error.validationErrors`` (or ``error.details`` for a namespace refusal).
            No MetaVersion was persisted.
        error_code: The refusal's ``error.code`` (``ASSET_VALIDATION_FAILED``,
            ``METADATA_NAMESPACE_NOT_GOVERNED``, ...), or ``None`` when the body carried none.
    """

    def __init__(
        self, message: str, validation_errors: list, error_code: str | None = None
    ) -> None:
        self.validation_errors = validation_errors
        self.error_code = error_code
        super().__init__(_with_reasons(message, validation_errors))

    @property
    def is_namespace_refusal(self) -> bool:
        """True when the namespace has no block, no usable major or the wrong scope (never a value error)."""
        return self.error_code in NAMESPACE_REFUSAL_CODES


class MetadataWriteUnavailable(NodeTransientError):  # noqa: N818 - matches the contract classes
    """The scope owner answered 503 (the schema service is unavailable); nothing was stored.

    A :class:`NodeTransientError`, so the node middleware retries it with the standard
    transient policy.

    Attributes:
        error_code: The response's ``error.code`` (``SCHEMA_UNAVAILABLE``), or ``None``.
    """

    def __init__(self, message: str, error_code: str | None = None) -> None:
        self.error_code = error_code
        super().__init__(message)


def _field_errors(error: dict[str, Any]) -> list:
    """The per-field errors of a 422 body: ``validationErrors``, else a list ``details``."""
    errors = error.get("validationErrors")
    if errors:
        return errors
    details = error.get("details")
    return details if isinstance(details, list) else []


def _raise_for_refusal(response: Any, default_message: str) -> None:
    """Raise the typed error for a 422 or 503 response; return for anything else."""
    status = response.status_code
    if status not in (422, 503):
        return
    try:
        error = response.json().get("error") or {}
    except Exception:
        error = {}
    code = error.get("code")
    message = error.get("message") or default_message
    if status == 503:
        raise MetadataWriteUnavailable(message, code)
    raise MetadataWriteRejected(message, _field_errors(error), code)


#: Field reasons kept in the message; the full list stays on ``validation_errors``.
_MAX_REASONS = 5


def _with_reasons(message: str, validation_errors: list) -> str:
    """The message plus the first few field reasons.

    The step's error document and the run's failure show only the message. Without the
    reasons it read "Metadata failed in-process schema validation" whatever was wrong,
    and neither a person nor the assistant could tell an unknown field from a value that
    was too long (found on a test deployment: a model answered a ``note`` key that descriptive.base
    refuses).
    """
    reasons = []
    for err in validation_errors or []:
        if not isinstance(err, dict):
            continue
        field = str(err.get("field") or err.get("path") or "").strip()
        text = str(err.get("message") or err.get("rule") or "").strip()
        if field or text:
            reasons.append(f"{field}: {text}" if field and text else field or text)
    if not reasons:
        return message
    more = len(reasons) - _MAX_REASONS
    shown = "; ".join(reasons[:_MAX_REASONS]) + (f"; and {more} more" if more > 0 else "")
    return f"{message}: {shown}"


class MetadataWriteClient:
    """The one sanctioned client for versioned scope-owner metadata writes.

    Args:
        http_client: A middleware ``HttpClient`` (carries tenant +
            correlation headers).
        node_run_id: The current NodeRun's id — stamped verbatim as
            ``createdByRunId`` on every write (join invariant).
        asset_service_url: Asset Service base URL (``ASSET_SERVICE_URL``).
        entity_service_url: Entity Service base URL (``ENTITY_SERVICE_URL``;
            both scope owners sit behind the shared API Gateway, so this
            usually equals ``asset_service_url``).
    """

    def __init__(
        self,
        *,
        http_client: Any,
        node_run_id: str,
        asset_service_url: str | None = None,
        entity_service_url: str | None = None,
    ) -> None:
        import os

        self._http = http_client
        self._node_run_id = node_run_id
        self._asset_url = (asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")).rstrip("/")
        self._entity_url = (
            entity_service_url
            or os.environ.get("ENTITY_SERVICE_URL", "")
            or os.environ.get("ASSET_SERVICE_URL", "")
        ).rstrip("/")

    # ------------------------------------------------------------------
    # Scope-owner writes
    # ------------------------------------------------------------------

    def write_asset_metadata(
        self,
        asset_id: str,
        *,
        namespace: str,
        value: dict[str, Any],
        confidence: float | None = None,
        compliance_status: str | None = None,
        write_mode_override: str | None = None,
        generated_by: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Versioned write to an asset-scoped namespace. Returns write state.

        ``contributions`` is the provenance contract's list of generation
        contributions for the value — build it with
        :func:`medialake_node_core.provenance.resolve_contributions`. It is the
        shape the owner stamps on the version; ``generated_by`` is the single-block
        form the 2.x writer nodes still send.

        ``generated_by`` is the prompt/model attribution of an AI-produced value
        (``{promptId, promptVersion?, promptAlias?, providerId?, modelId?,
        enforcementMode?, invocationId?, hops?, sourceStep?}`` — either
        spelling), stored on the version row as provenance.

        Returns a snake_case dict::

            {"meta_version": int, "alias": "production"|"candidate",
             "compliance_status": str, "gate_reason": str | None,
             "effective_write_mode": str | None, "provenance_verified": bool | None}

        Raises:
            MetadataWriteRejected: 422 — validation failed, or the namespace has no block / no
                usable major (``error_code``); nothing persisted.
            MetadataWriteUnavailable: 503 — the schema service is unavailable (retryable);
                nothing persisted.
            RuntimeError: transport/config failure or any other non-2xx response.
        """
        if not self._asset_url:
            raise RuntimeError(
                "MetadataWriteClient requires ASSET_SERVICE_URL for asset-scope writes."
            )
        endpoint = f"{self._asset_url}/v1/assets/{asset_id}/metadata"
        return self._patch(
            endpoint,
            namespace=namespace,
            value=value,
            confidence=confidence,
            compliance_status=compliance_status,
            write_mode_override=write_mode_override,
            generated_by=generated_by,
            contributions=contributions,
        )

    def write_segments(
        self,
        asset_id: str,
        *,
        namespace: str,
        items: list[dict[str, Any]],
        version: int | None = None,
        commit: bool = True,
        confidence: float | None = None,
        write_mode_override: str | None = None,
        model_id: str | None = None,
        producer: dict[str, Any] | None = None,
        propose: bool = False,
        generated_by: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
        replace_range: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        """Write 1..N segments of one namespace.

        SYNCHRONOUS and strict: one call writes a whole lane version (or one
        slice of a multi-call assembly) and — with ``commit=True`` (default) —
        publishes it in the same request with a single alias flip. Any invalid
        segment rejects the WHOLE batch with every failure named
        (:class:`MetadataWriteRejected`), and nothing persists. This replaces
        the deleted ``SegmentBatchExtracted`` event path: a rejection now
        reaches the caller instead of a DLQ.

        Assembly: pass ``commit=False`` on every call; the FIRST
        response returns the server-allocated ``version`` — thread it back on
        subsequent calls, then publish once with :meth:`commit_segments`. A
        single segment is a batch of one on the same route.

        Slice (``replace_range=(start_s, end_s)``): the server publishes the lane's
        current rows whose start lies outside the range plus ``items`` (which may be
        empty), conditioned on production not moving — one committed call, so it is
        incompatible with ``version``, ``commit=False`` and ``propose``.

        Args:
            asset_id: The asset the lane belongs to.
            namespace: The segment-grain namespace (body-carried, never path).
            items: ``[{"timeRange": {...OTIO...}, "payload": {...}, "id"?}]``.
            version: An open assembly's number (echo the first response).
            commit: Publish in this call (default) or stage for a later commit.
            confidence: Batch-level producer confidence for the write gate.
            write_mode_override: caller precedence (direct|gated|review).
            model_id: The concrete model that produced the segments — run
                provenance, never identity. Carried inside ``generatedBy``,
                which declares it; ignored when ``generated_by`` already names one.
            generated_by: Prompt/model attribution of the rows — the same block
                :meth:`write_asset_metadata` takes. Recorded on the lane version
                and every row; never affects the gate.
            producer: Which METHOD wrote the version — ``label``, ``prompt_id``,
                ``prompt_version`` — so several producers of one lane can be compared
                and promoted by producer. Provenance, never identity. A ``pipeline_id``
                here is accepted and NOT sent: the segment contract has no such field
                and the server derives the pipeline from the verified run.
            propose: Hold the version for review (``destination: candidate``) instead
                of publishing it, whatever the lane's write mode would allow.
            replace_range: The ``[start, end)`` seconds of the lane this write
                replaces (a slice write).

        Returns a snake_case dict::

            {"version": int, "alias": "production"|"candidate"|"open",
             "segment_count": int, "segment_ids": [str], "committed": bool,
             "gate_reason": str, "compliance_status": str}

        Raises:
            MetadataWriteRejected: 422 — validation failed, or no block / no usable major.
            MetadataWriteUnavailable: 503 — the schema service is unavailable (retryable).
            RuntimeError: transport/config failure, 409 stale version, or any
                other non-2xx.
        """
        if not self._asset_url:
            raise RuntimeError(
                "MetadataWriteClient requires ASSET_SERVICE_URL for segment-scope writes."
            )
        produced_by = self._produced_by(
            model_id=model_id,
            generated_by=generated_by,
            producer=producer,
            contributions=contributions,
        )
        body: dict[str, Any] = {
            "namespace": namespace,
            "items": items,
            "commit": commit,
            # Run provenance only — identity always derives from
            # the authenticated context server-side.
            "producedBy": produced_by,
        }
        if version is not None:
            body["version"] = version
        if confidence is not None:
            body["confidence"] = confidence
        if write_mode_override is not None:
            body["writeModeOverride"] = write_mode_override
        if propose:
            body["destination"] = "candidate"
        if replace_range is not None:
            start, end = replace_range
            body["replaceRange"] = {"startSeconds": start, "endSeconds": end}

        response = self._http.post(f"{self._asset_url}/v1/assets/{asset_id}/segments", json=body)
        data = self._segments_response(response)
        return {
            "version": data.get("version"),
            "alias": data.get("alias"),
            "segment_count": data.get("segmentCount"),
            "segment_ids": data.get("segmentIds", []),
            "committed": data.get("committed"),
            "gate_reason": data.get("gateReason"),
            "compliance_status": data.get("complianceStatus"),
        }

    def commit_segments(
        self,
        asset_id: str,
        *,
        namespace: str,
        version: int,
        confidence: float | None = None,
        write_mode_override: str | None = None,
        propose: bool = False,
        model_id: str | None = None,
        generated_by: dict[str, Any] | None = None,
        producer: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Publish an assembled candidate version — one alias flip.

        ``propose`` holds it for review (``destination: candidate``) instead.
        ``model_id`` / ``generated_by`` / ``producer`` fill the version's attribution
        when the staging calls did not record it (the server never overwrites what the
        allocating call recorded).

        Returns ``{"version", "alias", "segment_count", "gate_reason"}``; the
        ``alias`` names how far the write-mode gate let the commit advance
        (a gated/review namespace lands on ``candidate``).

        Raises:
            RuntimeError: 409 when ``version`` is no longer the open candidate
                (a concurrent assembly superseded it), or any other non-2xx.
        """
        if not self._asset_url:
            raise RuntimeError(
                "MetadataWriteClient requires ASSET_SERVICE_URL for segment-scope writes."
            )
        body: dict[str, Any] = {
            "namespace": namespace,
            "version": version,
            "producedBy": self._produced_by(
                model_id=model_id,
                generated_by=generated_by,
                producer=producer,
                contributions=contributions,
            ),
        }
        if confidence is not None:
            body["confidence"] = confidence
        if write_mode_override is not None:
            body["writeModeOverride"] = write_mode_override
        if propose:
            body["destination"] = "candidate"

        response = self._http.post(
            f"{self._asset_url}/v1/assets/{asset_id}/segments/commit", json=body
        )
        data = self._segments_response(response)
        return {
            "version": data.get("version"),
            "alias": data.get("alias"),
            "segment_count": data.get("segmentCount"),
            "gate_reason": data.get("gateReason"),
        }

    def _produced_by(
        self,
        *,
        model_id: str | None,
        generated_by: dict[str, Any] | None,
        producer: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """``producedBy`` for a segment call: the run id, plus attribution when known.

        Two attribution sources, one record. ``generated_by`` is the prompt/model that
        produced the rows (resolved from the run by the SDK). ``producer`` is which
        METHOD wrote the version — its ``label``, for comparing producers of one lane —
        and may also name the prompt; when the resolver found none, that prompt becomes
        ``generatedBy`` so the lane still links to it.

        **Only keys ``ProducedByRequest`` declares may be sent.** That model is a
        ``BaseRequest``, so ``extra="forbid"`` makes an undeclared key a 400 on the
        whole batch rather than a dropped field. It declares ``runId``, ``label``,
        ``generatedBy`` and ``contributions`` — and since ``One provenance stamp per
        metadata and segment version`` consolidated attribution into ``contributions``,
        nothing else. Two keys this used to send are therefore gone:

        * ``pipelineId`` — the server resolves the writer's pipeline from the VERIFIED
          run, so a client-asserted pipeline was redundant; the body never
          asserts identity.
        * ``modelId`` — it rides inside ``generatedBy``, which declares it. A bare model
          id with no block had nowhere else to go.

        Sending either failed EVERY segment write that named a producer, with
        ``producedBy.pipelineId: Extra inputs are not permitted`` — observed on
        ``video.shots`` from a scene-extraction run, where the batch was refused after
        the frame extraction and the embedding fan-out had already been paid for.
        """
        producer = producer or {}
        produced_by: dict[str, Any] = {"runId": self._node_run_id}
        if producer.get("label"):
            produced_by["label"] = producer["label"]
        if not generated_by and producer.get("prompt_id"):
            generated_by = {"prompt_id": producer["prompt_id"]}
            if producer.get("prompt_version") not in (None, ""):
                generated_by["prompt_version"] = producer["prompt_version"]
        if model_id:
            # camelCase deliberately: ``to_wire_generated_by`` reads ``modelId`` before
            # ``model_id``, so this is what makes an EXPLICIT model id win over the one
            # the block already carries — the precedence the top-level key used to have.
            generated_by = {**(generated_by or {}), "modelId": model_id}
        block = to_wire_generated_by(generated_by)
        if block:
            produced_by["generatedBy"] = block
        cleaned = _clean_contributions(contributions)
        if cleaned:
            produced_by["contributions"] = cleaned
        return produced_by

    def _segments_response(self, response: Any) -> dict[str, Any]:
        """Shared 422/no-2xx handling for the segment routes."""
        _raise_for_refusal(response, "Segment validation failed")
        if not 200 <= response.status_code < 300:
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except Exception:
                detail = ""
            msg = f"Segment write failed with status {response.status_code}."
            if detail:
                msg = f"{msg} {detail}"
            raise RuntimeError(msg)
        return response.json().get("data") or {}

    def write_entity_metadata(
        self,
        entity_id: str,
        *,
        namespace: str,
        value: dict[str, Any],
        confidence: float | None = None,
        compliance_status: str | None = None,
        write_mode_override: str | None = None,
        generated_by: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Versioned write to an entity-scoped namespace. Returns write state.

        Same response/raise contract — and the same ``generated_by`` attribution
        — as :meth:`write_asset_metadata`.
        """
        if not self._entity_url:
            raise RuntimeError(
                "MetadataWriteClient requires ENTITY_SERVICE_URL (or ASSET_SERVICE_URL) "
                "for entity-scope writes."
            )
        endpoint = f"{self._entity_url}/v1/entities/{entity_id}/metadata"
        return self._patch(
            endpoint,
            namespace=namespace,
            value=value,
            confidence=confidence,
            compliance_status=compliance_status,
            write_mode_override=write_mode_override,
            generated_by=generated_by,
            contributions=contributions,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _patch(
        self,
        endpoint: str,
        *,
        namespace: str,
        value: dict[str, Any],
        confidence: float | None,
        compliance_status: str | None,
        write_mode_override: str | None,
        generated_by: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            # Namespace rides in the body (E1 route shape) — one write route.
            "namespace": namespace,
            "value": value,
            # Created_by_run_id == node_run_id, stamped by the client so
            # a node author can never mis-attribute a write.
            "createdByRunId": self._node_run_id,
        }
        if confidence is not None:
            body["confidence"] = confidence
        if compliance_status is not None:
            body["complianceStatus"] = compliance_status
        if write_mode_override is not None:
            body["writeModeOverride"] = write_mode_override
        block = to_wire_generated_by(generated_by)
        if block:
            body["generatedBy"] = block
        cleaned = _clean_contributions(contributions)
        if cleaned:
            body["contributions"] = cleaned

        response = self._http.patch(endpoint, json=body)

        _raise_for_refusal(response, "Metadata validation failed")
        if not 200 <= response.status_code < 300:
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except Exception:
                detail = ""
            msg = f"Versioned metadata write failed with status {response.status_code}."
            if detail:
                msg = f"{msg} {detail}"
            raise RuntimeError(msg)

        payload = response.json()
        data = payload.get("data") or {}
        return {
            "meta_version": data.get("metaVersion"),
            "alias": data.get("alias"),
            "compliance_status": data.get("complianceStatus"),
            "validation_errors": data.get("validationErrors", []),
            "effective_write_mode": data.get("effectiveWriteMode"),
            "gate_reason": data.get("gateReason"),
            "provenance_verified": data.get("provenanceVerified"),
        }
