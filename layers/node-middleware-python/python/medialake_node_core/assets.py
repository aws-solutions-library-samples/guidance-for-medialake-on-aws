"""Tenant-scoped asset accessor used by node handlers.

Assets in Media Lake live in a separate content bucket under the prefix
``tenants/{tenant_id}/assets/{asset_id}``.  :class:`AssetAccessor`
exposes a narrow interface (``get``, ``put``, ``stream``, ``resolve``)
so node authors never need to build S3 keys, manage bucket names, or
call the Asset Service API directly.

Behaviour:

* ``ctx.assets`` is one of the mandatory utility helpers on
  :class:`NodeContext`.
* Tenant partitioning is enforced in software so a handler
  running under tenant ``t1`` cannot read ``t2``'s assets.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, TypeVar

from botocore.exceptions import ClientError

from medialake_node_core.errors import NodePermanentError
from medialake_node_core.service_errors import ServiceRefusedError, error_for_response

__all__ = [
    "AssetAccessor",
    "AssetNotFoundError",
    "MetadataValidationError",
    "PurposeForbidden",
    "ResolvedComponent",
    "ResolvedSubject",
    "ShareLinkCreation",
    "StorageTierRefusedError",
    "SubjectAmbiguousError",
    "SubjectArchivedError",
    "SubjectDeniedError",
    "SubjectServiceError",
    "SubjectUnavailableError",
    "SubjectUnresolvedError",
    "duration_seconds_of",
]

#: Default chunk size used by :meth:`AssetAccessor.stream_asset`.  Matches
#: the AWS SDK default for range reads.
_DEFAULT_CHUNK_SIZE = 8 * 1024

_T = TypeVar("_T")

#: 409 codes the layer retries once: a share-link write that lost its race twice,
#: and a hold placed against a rev another writer moved on.
_WRITE_CONFLICT = "CONFLICT"
_REVISION_CONFLICT = "REVISION_CONFLICT"

logger = logging.getLogger("node_middleware.assets")


class SubjectUnavailableError(RuntimeError):
    """Base: an asset could not be resolved to usable bytes.

    Every subclass is a HARD failure. Resolution never degrades to an empty
    result, a ``pending`` sentinel, or a fabricated path — those all produce a
    node that runs to completion against the wrong bytes (or no bytes) and
    reports success, which is strictly worse than stopping here.
    """

    def __init__(self, message: str, *, asset_id: str, accepts: list[str]) -> None:
        self.asset_id = asset_id
        self.accepts = list(accepts)
        super().__init__(message)


class SubjectUnresolvedError(SubjectUnavailableError):
    """No representation satisfies any entry in ``accepts``.

    The fix is to produce one (run the proxy step first) or to widen ``accepts``.
    """


class SubjectArchivedError(SubjectUnavailableError):
    """The essence exists but is in archival storage.

    Distinct from :class:`SubjectUnresolvedError` because the fix is a restore, not a
    re-ingest, and a caller handed the same error for both cannot choose between
    waiting and giving up.
    """


class SubjectAmbiguousError(SubjectUnavailableError):
    """The representation has multiple components and no single entry point.

    The caller asked for one component. Ask for all of them instead.
    """


class SubjectDeniedError(SubjectUnavailableError):
    """The resolving identity is not entitled to this representation."""


class SubjectServiceError(SubjectUnavailableError):
    """The Asset Service itself failed (5xx) — the subject's status is UNKNOWN.

    Deliberately distinct from :class:`SubjectUnresolvedError`. "Nothing matched
    your accepts" is a fact about the asset and is deterministic; "the service
    that would have told me returned 503" is a fact about the service and is not.
    Collapsing the two — which is what mapping every unrecognised error code to
    ``SubjectUnresolvedError`` did — makes a transient outage indistinguishable
    from a genuinely missing representation, and the middleware then classifies a
    blip as permanent and fails the run outright.

    ``HttpClient`` has already exhausted its own 5xx backoff by the time this is
    raised, so this classifies as ``NodeTransientError`` for ONE more bounded
    attempt at the Step Functions level rather than an unbounded wait: that is the
    window a rolling Asset Service deploy needs, and it is longer than the
    in-process budget.
    """


@dataclass(frozen=True, slots=True)
class ResolvedComponent:
    """One component of a resolved subject, with its location.

    ``uri`` is always present. ``signed_url`` is only populated once something
    actually asks for it — see :meth:`ResolvedSubject.url`.
    """

    component_id: str
    role: str
    kind: str | None = None
    format: str | None = None
    uri: str | None = None
    signed_url: str | None = None
    delivery: str | None = None
    storage_class: str | None = None
    storage_status: str | None = None
    #: The multipart upload still producing these bytes while ``storage_status`` is
    #: ``receiving`` (S3 GetPart first-part intake). Only resolved for a caller that
    #: passed ``constraints={"allowReceiving": True}``; the caller reads the parts.
    upload_id: str | None = None
    #: Frame/segment addressing descriptor for a sequence component
    #: (``{prefix, template, index, start, end, rate}``). This is why a
    #: forty-thousand-frame sequence is one component and not forty thousand.
    sequence: dict[str, Any] | None = None


@dataclass
class ResolvedSubject:
    """The asset a node was handed, resolved to a representation and components.

    ``components`` is ALWAYS a list — length 1 for a single file — so a handler
    never branches on structure to read its own input.

    Signing is deferred. The inventory is fetched unsigned, and the first call to
    :meth:`url` re-resolves once with signing on and memoizes the result. That
    keeps a node that touches one of forty components from paying to mint forty
    URLs, and keeps a long-running node from holding URLs minted fifteen minutes
    before use.
    """

    asset_id: str
    representation_id: str
    purpose: str
    purpose_requested: list[str]
    structure: str
    components: list[ResolvedComponent]
    primary_component_id: str | None = None
    #: Identity of the winning copy, when the resolver reports it (additive fields on
    #: ``POST /assets/{id}/resolve``). ``version_id`` is the id of the representation
    #: version that won; ``content_hash`` its essence hash;
    #: ``derived_from`` the stored pointer ``{representation_id, version_id?, asset_id?}``.
    #: A node that registers a derivative or pins what it read carries these
    #: forward instead of re-resolving "current" later.
    version_id: str | None = None
    content_hash: str | None = None
    derived_from: dict[str, Any] | None = None
    #: When the run's subject is an ASSET SEGMENT, the extent it
    #: names (``{"kind": "time_range", "timeRange": {...}}`` and friends) and the rows
    #: it came from; ``None`` for a whole-asset subject. The representation and
    #: components above are the OWNING asset's — a segment is an asset plus an extent,
    #: never a different file.
    segment: dict[str, Any] | None = None
    provenance: list[dict[str, Any]] = field(default_factory=list)
    #: ``{namespace: version}`` pinned when the run STARTED (the trigger worker's
    #: snapshot), so a node reads the lane the run was launched on even if production
    #: has moved since: pass it to :meth:`AssetAccessor.list_segments` as ``version=``.
    pinned_versions: dict[str, int] = field(default_factory=dict)
    #: ``{"representationId", "versionId"}``: the SOURCE representation version this run
    #: was started for. The middleware resolves against it,
    #: and a derivative registered from this subject records ``versionId`` as its source
    #: version (its slot). ``None`` when the producer pinned nothing.
    source_pin: dict[str, Any] | None = None
    #: The source version the resolved representation was made from (for a derivative),
    #: and whether the requested ``source_pin`` found a matching generation.
    source_version_id: str | None = None
    source_pin_matched: bool | None = None
    #: Injected by :meth:`AssetAccessor.resolve_subject` so :meth:`url` can
    #: perform the one signing round trip on demand.
    _signer: Any = None
    _signed: bool = False

    def segment_window_ms(self) -> tuple[int, int] | None:
        """``(start_ms, end_ms)`` of a time-based segment extent; ``None`` otherwise.

        A ``time_point`` is a zero-length window at the instant. Page and region
        extents have no time window and return ``None`` — read :attr:`segment`.
        """
        from medialake_node_core.refs import _parse_extent

        if not self.segment:
            return None
        extent = _parse_extent(self.segment)
        if extent.kind == "time_range":
            start_us, end_us = extent.time_range.microseconds
            return start_us // 1000, -(-end_us // 1000)
        if extent.kind == "time_point":
            at_ms = extent.time.microseconds // 1000
            return at_ms, at_ms
        return None

    def primary(self) -> ResolvedComponent:
        """The entry-point component.

        Raises:
            SubjectAmbiguousError: The structure offers no entry point. Read
                :attr:`components` instead of being handed an arbitrary track.
        """
        if self.primary_component_id is None:
            raise SubjectAmbiguousError(
                f"representation {self.representation_id!r} of asset {self.asset_id!r} "
                f"({self.structure}) has {len(self.components)} components and no single "
                "entry point; read .components instead",
                asset_id=self.asset_id,
                accepts=self.purpose_requested,
            )
        return self.component(self.primary_component_id)

    def component(self, component_id: str) -> ResolvedComponent:
        """One component by id."""
        for component in self.components:
            if component.component_id == component_id:
                return component
        raise KeyError(f"component {component_id!r} is not part of {self.representation_id!r}")

    def by_role(self, slot: str) -> list[ResolvedComponent]:
        """Every component whose role is, or is a discriminator of, ``slot``.

        ``by_role("audio")`` returns ``audio.dialogue`` and ``audio.music`` as well
        as a bare ``audio``, so a caller asking for "the audio tracks" does not have
        to know which discriminators a producer chose.
        """
        return [
            component
            for component in self.components
            if component.role == slot or component.role.startswith(f"{slot}.")
        ]

    def url(self, component_id: str | None = None) -> str:
        """A fetchable URL for one component, signing on first use.

        ``component_id`` defaults to the primary component.
        """
        target = self.primary().component_id if component_id is None else component_id
        if not self._signed:
            self._sign()
        component = self.component(target)
        if not component.signed_url:
            raise SubjectUnavailableError(
                f"component {target!r} of asset {self.asset_id!r} has no fetchable URL",
                asset_id=self.asset_id,
                accepts=self.purpose_requested,
            )
        return component.signed_url

    def _sign(self) -> None:
        if self._signer is None:
            raise SubjectUnavailableError(
                f"subject {self.asset_id!r} was resolved without a signer; "
                "url() needs the accessor that produced it",
                asset_id=self.asset_id,
                accepts=self.purpose_requested,
            )
        signed = self._signer()
        self.components = signed.components
        self.primary_component_id = signed.primary_component_id
        self._signed = True


class StorageTierRefusedError(RuntimeError):
    """The asset service refused a storage placement or retrieval (asset-storage-tiering).

    A deterministic refusal (``TIERING_NOT_ENABLED``, ``CONNECTOR_READ_ONLY``,
    ``TIER_CHANGE_CONFLICT``, ``MANAGED_ROOT_NOT_TIERABLE`` …): the same call will be
    refused the same way, so the node fails permanently and names the reason.
    """

    def __init__(self, message: str, *, code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class PurposeForbidden(Exception):  # noqa: N818 — established public name; nodes catch it
    """Raised when the Asset Service rejects a purpose change as forbidden.

    This maps to HTTP 422 with ``error.code == "REPRESENTATION_PURPOSE_FORBIDDEN"``
    returned by ``PATCH /v1/assets/{asset_id}/representations/{rep_id}``.

    The ``message`` attribute contains the human-readable reason from the
    error body.
    """


class MetadataValidationError(Exception):
    """Raised when the Asset Service rejects metadata due to a schema violation.

    This maps to HTTP 422 with ``error.code == "ASSET_VALIDATION_FAILED"``
    returned by ``PATCH /v1/assets/{asset_id}/metadata``.

    Attributes:
        validation_errors: List of per-field validation error dicts from
            ``error.validationErrors`` in the 422 response body.
    """

    def __init__(self, message: str, validation_errors: list) -> None:
        self.validation_errors = validation_errors
        super().__init__(message)


class EmbeddingSetAlreadyFinalizedError(RuntimeError):
    """The EmbeddingSet's readiness was already written (HTTP 409).

    Readiness is written exactly once — a redriven finalize step hitting
    this is the IDEMPOTENT case (the earlier attempt landed), which callers
    usually treat as success rather than failure. Distinct from the generic
    ``RuntimeError`` so that distinction is a type check, not string parsing.
    """


class AssetNotFoundError(LookupError):
    """Raised when an asset does not exist under the tenant's prefix.

    Attributes:
        tenant_id: The tenant the lookup was scoped to.
        asset_id: The asset id that was not found.
    """

    def __init__(self, *, tenant_id: str, asset_id: str) -> None:
        self.tenant_id = tenant_id
        self.asset_id = asset_id
        super().__init__(f"Asset {asset_id!r} not found for tenant {tenant_id!r}")


@dataclass(frozen=True)
class ShareLinkCreation:
    """What :meth:`AssetAccessor.create_share_link` made.

    ``link`` is the route's link (camelCase keys); ``created`` is ``False`` when the
    idempotency key replayed an existing link (200) and ``True`` for a new one (201).
    """

    link: dict[str, Any]
    created: bool


class AssetAccessor:
    """Tenant-partitioned S3 accessor for Media Lake content assets.

    Also exposes :meth:`resolve` to call the Asset Service per-asset
    resolver endpoint (``POST /v1/assets/{id}/resolve``) so node handlers
    can obtain a signed URL by capability without building HTTP calls by
    hand.

    Args:
        content_bucket: Name of the content bucket that stores assets.
        tenant_id: Tenant id used to scope all reads/writes.
        s3_client: Optional injected ``boto3`` S3 client for tests.
            When ``None``, a lazy client is created on first use.
        http_client: Optional :class:`~medialake_node_core.http_client.HttpClient`
            instance used by :meth:`resolve` to call the Asset Service.
            When ``None``, :meth:`resolve` raises :class:`RuntimeError`.
        asset_service_url: Base URL of the Asset Service (e.g.
            ``"https://asset-service.internal"``).  Read from the
            ``ASSET_SERVICE_URL`` environment variable when not supplied
            directly.  Required for :meth:`resolve`.
    """

    def __init__(
        self,
        *,
        content_bucket: str,
        tenant_id: str,
        s3_client: Any = None,
        http_client: Any = None,
        asset_service_url: str | None = None,
        pipeline_run_id: str | None = None,
        node_run_id: str | None = None,
        storage_roots: Any = None,
    ) -> None:
        from medialake_node_core.locations import StorageRoots

        self.content_bucket = content_bucket
        # The managed storage roots this node writes to (Derived, pipeline data, …), so a
        # registration names an object by root and key, never by bucket.
        self.storage_roots: StorageRoots = storage_roots or StorageRoots.from_environment(
            data_bucket=content_bucket
        )
        self.tenant_id = tenant_id
        self._s3_client = s3_client
        self._http_client = http_client
        # Accept an explicit URL or fall back to the environment variable.
        self._asset_service_url: str | None = asset_service_url
        # The producing pipeline execution id (Step Functions execution). When
        # set, every representation this accessor registers is auto-stamped with
        # ``produced_by.pipeline_run_id`` so the Pipeline Execution Observability
        # consumer can attribute produced assets back to their run. Node
        # authors never have to thread this by hand.
        self._pipeline_run_id: str | None = pipeline_run_id
        # The NodeRun grain: when set, produced_by is additionally
        # stamped with ``nodeRunId`` so the graph projector joins the
        # Representation back onto its NodeRun
        # (``produced_by.nodeRunId == node_run_id`` join invariant).
        self._node_run_id: str | None = node_run_id
        #: The source version this run was started for (``{"representationId",
        #: "versionId"}``), set by the middleware for the run's one subject asset
        #: (``source_pin_asset_id``). A resolve of that asset reads the generation that
        #: belongs to it, and a derivative registered from that representation records
        #: the version it was made from.
        self.source_pin: dict[str, Any] | None = None
        self.source_pin_asset_id: str | None = None
        # Lineage summary of every representation registered through this
        # accessor, in ``NodeRunCompleted.generated[]`` item shape
        # (``{kind, id, asset_id}``). Read by the middleware when it emits
        # the completion event.
        self.registered_representations: list[dict[str, Any]] = []

    @property
    def client(self) -> Any:
        """Return the injected S3 client or a lazy ``boto3`` client."""
        if self._s3_client is None:
            import boto3

            self._s3_client = boto3.client("s3")
        return self._s3_client

    def _key(self, asset_id: str) -> str:
        """Build the S3 key for ``asset_id`` under the tenant's prefix."""
        return f"tenants/{self.tenant_id}/assets/{asset_id}"

    def asset_uri(self, asset_id: str) -> str:
        """Return the canonical ``s3://`` URI for ``asset_id``."""
        return f"s3://{self.content_bucket}/{self._key(asset_id)}"

    def get_asset(self, asset_id: str) -> bytes:
        """Read an asset's bytes into memory.

        Args:
            asset_id: Asset identifier.

        Returns:
            The asset's raw bytes.

        Raises:
            AssetNotFoundError: If the asset does not exist.
        """
        try:
            resp = self.client.get_object(
                Bucket=self.content_bucket,
                Key=self._key(asset_id),
            )
        except ClientError as exc:
            if _is_not_found(exc):
                raise AssetNotFoundError(
                    tenant_id=self.tenant_id,
                    asset_id=asset_id,
                ) from exc
            raise
        body = resp["Body"].read()
        return body if isinstance(body, bytes) else bytes(body)

    def put_asset(
        self,
        asset_id: str,
        body: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Upload bytes as an asset under the tenant's prefix.

        Args:
            asset_id: Asset identifier.
            body: Raw bytes to upload.
            content_type: MIME type set on the S3 object.

        Returns:
            The ``s3://`` URI of the newly written asset.
        """
        self.client.put_object(
            Bucket=self.content_bucket,
            Key=self._key(asset_id),
            Body=body,
            ContentType=content_type,
        )
        return self.asset_uri(asset_id)

    def stream_asset(
        self,
        asset_id: str,
        chunk_size: int = _DEFAULT_CHUNK_SIZE,
    ) -> Iterator[bytes]:
        """Yield an asset's bytes in ``chunk_size`` chunks.

        Args:
            asset_id: Asset identifier.
            chunk_size: Number of bytes to read per iteration.  Defaults
                to 8 KiB.

        Yields:
            Successive chunks of the asset's body.

        Raises:
            AssetNotFoundError: If the asset does not exist.
        """
        try:
            resp = self.client.get_object(
                Bucket=self.content_bucket,
                Key=self._key(asset_id),
            )
        except ClientError as exc:
            if _is_not_found(exc):
                raise AssetNotFoundError(
                    tenant_id=self.tenant_id,
                    asset_id=asset_id,
                ) from exc
            raise
        stream = resp["Body"]
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            yield chunk if isinstance(chunk, bytes) else bytes(chunk)

    def location(
        self,
        uri: str,
        *,
        version_id: str | None = None,
        storage_class: str | None = None,
    ) -> dict[str, Any]:
        """The Location to register for an object this node wrote at ``s3://bucket/key``.

        Returns ``{"rootId", "key"}`` (plus ``versionId``/``storageClass`` when given),
        the only shape the asset service accepts. The bucket must be one of the
        platform's managed roots (Derived, pipeline data, uploads).

        Raises:
            medialake_node_core.locations.UnknownStorageBucketError: any other bucket.
        """
        return self.storage_roots.location(uri, version_id=version_id, storage_class=storage_class)

    def register_representation(
        self,
        asset_id: str,
        *,
        purposes: list[str],
        structure: str,
        technical: dict[str, Any],
        derived_from: dict[str, Any] | None,
        components: list[dict[str, Any]],
        produced_by: dict[str, Any] | None = None,
        representation_id: str | None = None,
        size_bytes: int | None = None,
        require_pending_tag_clear: bool = False,
    ) -> dict[str, Any]:
        """Register a new representation produced by a derive node.

        Calls ``POST /v1/assets/{asset_id}/representations`` on the Asset
        Service and returns a snake_case dict with the registered IDs.

        The Asset Service accepts camelCase request bodies
        (``BaseRequest`` ``alias_generator=to_camel``) and wraps the
        response in a ``data`` envelope with camelCase keys.  This method
        handles both conversions so node authors never touch raw HTTP.

        Args:
            asset_id: The source asset to attach the representation to.
            purposes: List of purpose tags (e.g. ``["editing_proxy"]``).
            structure: Layout hint (e.g. ``"single_file"``).
            technical: Arbitrary technical metadata dict.
            derived_from: Lineage pointer (e.g.
                ``{"representationId": "rep-original"}``), or ``None``.
            components: List of component dicts describing the files.
            produced_by: Optional provenance dict (e.g.
                ``{"kind": "node_run", "nodeRunId": "run-42"}``).
            require_pending_tag_clear: When true, every managed S3 location must
                have its lifecycle-pending tag cleared before success is returned.
                The registration remains idempotent, so a retry reaffirms the
                representation and retries tag clearing. Defaults to false for
                existing callers.

        Returns:
            A dict with snake_case keys::

                {
                    "asset_id": str,
                    "representation_id": str,
                    "purposes": list[str],
                }

        Raises:
            RuntimeError: If the accessor was not configured with an
                ``http_client`` or ``asset_service_url``.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.register_representation requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.register_representation requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)

        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}/representations"

        # The Asset Service request model uses alias_generator=to_camel, so
        # snake_case field names must be sent as camelCase.
        body: dict[str, Any] = {
            "purposes": purposes,
            "structure": structure,
            "technical": technical,
            "components": components,
        }
        if derived_from is not None:
            body["derivedFrom"] = _with_source_version(derived_from, self.source_pin)
        # Total essence bytes for this representation. Without it the Asset
        # Service writes size_bytes=None (the field is optional), so every
        # pipeline-produced representation showed no size in the UI and an
        # asset's total storage could not be summed — while the producing nodes
        # already knew the number and were dropping it into `technical` under
        # three different ad-hoc key names. The connector-ingest path has always
        # sent its equivalent, which is why only source_original had a size.
        if size_bytes is not None:
            body["sizeBytes"] = size_bytes
        # Auto-stamp the producing execution so the observability consumer can
        # attribute this representation to its run. An explicit
        # ``produced_by`` from the caller wins; otherwise, when the accessor
        # knows its pipeline run, synthesise a node_run provenance. The Asset
        # Service normalises keys, so pipeline_run_id is carried through.
        if produced_by is None and self._pipeline_run_id:
            produced_by = {"kind": "node_run", "pipeline_run_id": self._pipeline_run_id}
        elif produced_by is not None and self._pipeline_run_id:
            produced_by = {
                "pipeline_run_id": self._pipeline_run_id,
                **produced_by,
            }
        # Join invariant: stamp the minted NodeRun id so the graph
        # projector joins the Representation back onto its NodeRun
        # (``produced_by.nodeRunId == node_run_id``). Caller-supplied values win.
        if self._node_run_id:
            if produced_by is None:
                produced_by = {"kind": "node_run", "nodeRunId": self._node_run_id}
            else:
                produced_by = {"nodeRunId": self._node_run_id, **produced_by}
        if produced_by is not None:
            body["producedBy"] = produced_by
        # Identity-addressed producers (e.g. the MediaConvert proxy finalize)
        # supply the id so they can write the object key before registering.
        if representation_id is not None:
            body["representationId"] = representation_id

        response = self._http_client.post(endpoint, json=body)

        # Any non-2xx is a hard failure — surface it instead of parsing an error body
        # into a result that reads exactly like a success. `HttpClient` does not raise
        # on 4xx, and every sibling method here guards (update_metadata,
        # reclassify_representation, get_asset); this one did not.
        #
        # The consequence was not a lost log line. On a 400 the envelope has no
        # `data`, so `representationId` came back None while `purposes` fell back to
        # the REQUESTED value — producing a result indistinguishable from a
        # registration that worked. `representation-register` logged
        # DERIVE_COMPLETED with the purposes it had asked for and the pipeline went
        # green, while the representation did not exist. Every thumbnail-ladder
        # registration was rejected with
        #   400 "'image_set' is not a valid RepresentationStructure"
        # and reported as success for as long as the ladder has shipped.
        if response.status_code == 409:
            try:
                error = response.json().get("error") or {}
            except Exception:
                error = {}
            if error.get("code") == "STALE_SOURCE_VERSION":
                # A run for a newer source version already
                # produced this representation. This run did its work; its output is
                # simply not the current one. Reported, not raised.
                return {
                    "asset_id": asset_id,
                    "representation_id": representation_id,
                    "purposes": list(purposes),
                    "superseded_by_newer_source": True,
                    "message": str(error.get("message") or ""),
                }
        if not 200 <= response.status_code < 300:
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except Exception:
                detail = ""
            msg = (
                f"Representation registration failed for {asset_id!r} with status "
                f"{response.status_code} (purposes={purposes}, structure={structure!r})."
            )
            if detail:
                msg = f"{msg} {detail}"
            raise RuntimeError(msg)

        # Unwrap the {"data": {...}} envelope and translate camelCase → snake_case.
        payload = response.json()
        data = payload.get("data") or {}
        result = {
            "asset_id": data.get("assetId", asset_id),
            "representation_id": data.get("representationId"),
            "purposes": data.get("purposes", purposes),
            # What the Asset Service actually did. Identity-addressed producers re-register
            # the same representation on every run, so the interesting fact is no longer "it
            # registered" but which of three things happened: created it, found it already
            # current, or superseded it because the bytes changed. `superseded_from` is None
            # unless this call bumped the version.
            "version_id": data.get("versionId"),
            "created": bool(data.get("created", True)),
            "superseded_from": data.get("supersededFrom"),
            # A render for an older source version than the derivative serves:
            # kept in its slot, nothing current changed.
            "overtaken": bool(data.get("overtaken", False)),
        }
        # A 2xx with no representation id is still a failure, and one that would
        # otherwise propagate as a None id into lineage and the node's output.
        if not result["representation_id"]:
            msg = (
                f"Representation registration for {asset_id!r} returned "
                f"{response.status_code} without a representationId; "
                "cannot report what was registered."
            )
            raise RuntimeError(msg)
        if result["superseded_from"] is not None:
            logger.info(
                "representation superseded: bytes changed under an existing identity",
                extra={
                    "asset_id": str(result["asset_id"]),
                    "representation_id": str(result["representation_id"]),
                    "from_version_id": result["superseded_from"],
                    "to_version_id": result["version_id"],
                },
            )
        # Record the lineage summary for NodeRunCompleted.generated[].
        if result["representation_id"]:
            self.registered_representations.append(
                {
                    "kind": "representation",
                    "id": str(result["representation_id"]),
                    "asset_id": str(result["asset_id"]),
                },
            )
        # The bytes are now referenced by the catalog: take them off the orphan
        # sweep. Existing callers keep best-effort behaviour; managed-output
        # registrars opt into strict clearing because a green registration whose
        # file still has the seven-day pending tag is not durable. A retry safely
        # reaffirms the deterministic registration and retries this clear.
        self._clear_pending_tags(components, strict=require_pending_tag_clear)
        return result

    def _clear_pending_tags(
        self, components: list[dict[str, Any]], *, strict: bool = False
    ) -> None:
        """Clear pending tags; optionally fail retryably when a clear is uncertain."""
        from medialake_node_core.s3_helpers import clear_pending_tag

        for component in components or []:
            if not isinstance(component, dict):
                continue
            for location in component.get("locations") or []:
                if not isinstance(location, dict):
                    continue
                uri = self.storage_roots.uri_of(location) or ""
                if not uri.startswith("s3://"):
                    continue
                if uri.endswith("/"):
                    # A folder location (s3-copy prefix mode's frame_sequence component)
                    # is a prefix, not an object. Prefix copies are never pending-tagged,
                    # so there is nothing to clear, and GetObjectTagging on the prefix
                    # answers NoSuchKey.
                    continue
                try:
                    clear_pending_tag(self.client, uri)
                except Exception as exc:
                    logger.warning(
                        "could not clear the pending tag on a registered managed file",
                        extra={"uri": uri, "strict": strict},
                        exc_info=True,
                    )
                    if strict and str(location.get("rootId", "")).startswith("managed:"):
                        from medialake_node_core.errors import NodeTransientError

                        raise NodeTransientError(
                            "registered managed file is still lifecycle-pending; "
                            f"retry registration to clear its tag ({uri})"
                        ) from exc

    def reclassify_representation(
        self,
        *,
        asset_id: str,
        representation_id: str,
        add_purposes: list[str],
        remove_purposes: list[str] | None = None,
        technical: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Promote or reclassify an existing representation (zero-copy).

        Calls ``PATCH /v1/assets/{asset_id}/representations/{representation_id}``
        on the Asset Service and returns a snake_case dict with the updated
        classification state.

        Used by "promote" nodes (e.g. MediaInfo) to add purposes such as
        ``"original"`` to an already-ingested ``"source_original"``
        representation without re-uploading any content.

        The Asset Service accepts camelCase request bodies and wraps successful
        responses in a ``data`` envelope with camelCase keys.  This method
        handles both conversions so node authors never touch raw HTTP.

        Args:
            asset_id: The asset that owns the representation.
            representation_id: The representation to reclassify.
            add_purposes: List of purpose tags to add (always sent; never omitted).
            remove_purposes: List of purpose tags to remove, or ``None`` to skip.
            technical: Updated technical metadata dict, or ``None`` to skip.
            status: Updated availability status string, or ``None`` to skip.

        Returns:
            A dict with snake_case keys::

                {
                    "asset_id": str,
                    "representation_id": str,
                    "purposes": list[str],
                    "version_id": str,
                    "technical_changed": bool,
                }

        Raises:
            PurposeForbidden: If the Asset Service returns HTTP 422 with
                ``error.code == "REPRESENTATION_PURPOSE_FORBIDDEN"`` (e.g.
                trying to add ``"master"`` to a ``"source_original"`` rep).
            AssetNotFoundError: If the Asset Service returns HTTP 404.
            NodeTransientError: If the Asset Service returns a 5xx status.
            RuntimeError: If the Asset Service returns any other non-2xx
                status, or the accessor was not configured with an
                ``http_client`` or ``asset_service_url``.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.reclassify_representation requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.reclassify_representation requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)

        endpoint = (
            f"{base_url.rstrip('/')}/v1/assets/{asset_id}/representations/{representation_id}"
        )

        # The Asset Service request model uses camelCase field names.
        # addPurposes is always present; optional fields are only included when provided.
        body: dict[str, Any] = {"addPurposes": add_purposes}
        if remove_purposes is not None:
            body["removePurposes"] = remove_purposes
        if technical is not None:
            body["technical"] = technical
        if status is not None:
            body["status"] = status

        response = self._http_client.patch(endpoint, json=body)

        # HTTP 422: the source_original invariant guard (or other purpose rule).
        # The body shape is: {"data": null, "error": {"code": "...", "message": "..."}}
        if response.status_code == 422:
            payload = response.json()
            error = payload.get("error") or {}
            message = error.get("message", "Representation purpose change is forbidden")
            raise PurposeForbidden(message)

        if response.status_code == 404:
            raise AssetNotFoundError(tenant_id=self.tenant_id, asset_id=asset_id)

        # Any other non-2xx is a hard failure. Parsing an error body (e.g. API
        # Gateway's 502 {"message": "Internal server error"}) as an empty data
        # envelope fabricates "version: None, technical_changed: False" and hides
        # the real Asset Service failure. 5xx is retryable; 4xx is not.
        if not 200 <= response.status_code < 300:
            try:
                body_json = response.json() or {}
                detail = (body_json.get("error") or {}).get("message") or body_json.get(
                    "message", ""
                )
            except Exception:
                detail = ""
            msg = (
                f"Representation reclassification failed for {asset_id!r}/"
                f"{representation_id!r}: Asset Service returned {response.status_code}."
            )
            if detail:
                msg = f"{msg} {detail}"
            if response.status_code >= 500:
                from medialake_node_core.errors import NodeTransientError

                raise NodeTransientError(msg)
            raise RuntimeError(msg)

        # On success (2xx), unwrap the {"data": {...}} envelope and translate
        # camelCase → snake_case keys.
        payload = response.json()
        data = payload.get("data") or {}
        return {
            "asset_id": data.get("assetId", asset_id),
            "representation_id": data.get("representationId", representation_id),
            "purposes": data.get("purposes", []),
            "version_id": data.get("versionId"),
            "technical_changed": data.get("technicalChanged", False),
        }

    def reclassify_asset(
        self,
        *,
        asset_id: str,
        media_type: str,
        reason: str | None = None,
        confidence: float | None = None,
        only_if: list[str] | None = None,
    ) -> dict[str, Any]:
        """Correct an asset's closed ``mediaType`` after ingest.

        Calls ``PATCH /v1/assets/{asset_id}/classification`` on the Asset Service.

        Ingest classification is a best guess from magic bytes with a filename
        fallback, so an extensionless object, an octet-stream upload or a
        mislabelled file can land as ``other`` and match no pipeline. This lets a
        pipeline that has actually looked at the content write the verdict back.

        Only the closed ``mediaType`` axis is settable here; the open ``format``
        axis belongs to the representation (see :meth:`reclassify_representation`).

        Args:
            asset_id: The asset to reclassify.
            media_type: One of video, audio, image, caption, document, project,
                model, archive, other.
            reason: Human-readable justification, carried into the emitted
                ``AssetReclassified`` event for auditability.
            confidence: Optional 0-1 score — meaningful when the verdict came from
                a model rather than from file structure.
            only_if: Apply the change only when the asset's CURRENT media type is
                one of these (e.g. ``["other"]``). Evaluated server-side, so it
                cannot race against a concurrent write.

        Returns:
            A dict with snake_case keys::

                {
                    "asset_id": str,
                    "media_type": str,
                    "previous_media_type": str,
                    "changed": bool,
                    "skipped": bool,
                    "skipped_reason": str,
                }

            ``changed`` is ``False`` when the asset already had that media type
            (the call is idempotent and emits no event) or when ``only_if``
            excluded it, in which case ``skipped`` is ``True``.

        Raises:
            AssetNotFoundError: If the Asset Service returns HTTP 404.
            RuntimeError: On any other non-2xx response (409, 422, 5xx, ...), or if
                the accessor was not configured with an ``http_client`` or
                ``asset_service_url``.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.reclassify_asset requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.reclassify_asset requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL "
                "environment variable."
            )
            raise RuntimeError(msg)

        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}/classification"

        # The Asset Service request model uses camelCase field names.
        body: dict[str, Any] = {"mediaType": media_type}
        if reason is not None:
            body["reason"] = reason
        if confidence is not None:
            body["confidence"] = confidence
        if only_if is not None:
            body["onlyIf"] = only_if

        response = self._http_client.patch(endpoint, json=body)

        if response.status_code == 404:
            raise AssetNotFoundError(tenant_id=self.tenant_id, asset_id=asset_id)

        # Any other non-2xx (409 concurrent write, 422 invalid mediaType, 5xx, ...)
        # is a hard failure — surface it instead of parsing an error body into a
        # fabricated "changed: False" result that reads exactly like a guarded skip.
        # Mirrors update_metadata's guard.
        if not 200 <= response.status_code < 300:
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except Exception:
                detail = ""
            msg = (
                f"Asset reclassification failed for {asset_id!r} with status "
                f"{response.status_code}."
            )
            if detail:
                msg = f"{msg} {detail}"
            raise RuntimeError(msg)

        payload = response.json()
        data = payload.get("data") or {}
        return {
            "asset_id": data.get("assetId", asset_id),
            "media_type": data.get("mediaType", media_type),
            "previous_media_type": data.get("previousMediaType", ""),
            "changed": bool(data.get("changed", False)),
            "skipped": bool(data.get("skipped", False)),
            "skipped_reason": data.get("skippedReason", ""),
        }

    def update_metadata(
        self,
        asset_id: str,
        *,
        namespace: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        """Apply schema-scoped metadata to an asset.

        Calls ``PATCH /v1/assets/{asset_id}/metadata`` with a body of the
        form ``{namespace: metadata}`` where the top-level key is the
        namespace id and the value is the fields dict.

        .. warning:: Lineage-blind. This is the USER-patch shape: it carries no
           ``createdByRunId`` and no ``generatedBy``, so the version it writes is
           attributed to the node's service principal with no run, no pipeline
           and no prompt — the metadata tab can link it to nothing. Pipeline
           writes belong in ``update-asset-metadata`` via
           :class:`~medialake_node_core.metadata_write.MetadataWriteClient`,
           which stamps both. Kept for existing callers; do not add new ones.

        Args:
            asset_id: The asset to update.
            namespace: The metadata namespace id (e.g. ``"technical"``,
                ``"rights"``).
            metadata: Dict of field values for the given namespace.

        Returns:
            A dict with snake_case keys::

                {
                    "asset_id": str,
                    "compliance_status": str | None,
                    "validation_errors": list,
                }

        Raises:
            MetadataValidationError: If the Asset Service returns HTTP 422
                with ``error.code == "ASSET_VALIDATION_FAILED"``.
            RuntimeError: If the accessor was not configured with an
                ``http_client`` or ``asset_service_url``.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.update_metadata requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.update_metadata requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)

        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}/metadata"

        # Body is schema-scoped: the top-level key is the namespace id.
        body: dict[str, Any] = {namespace: metadata}

        response = self._http_client.patch(endpoint, json=body)

        # HTTP 422: metadata schema validation failed.
        # Body shape: {"data": null, "error": {"code": "ASSET_VALIDATION_FAILED",
        #              "message": ..., "validationErrors": [...]}}
        if response.status_code == 422:
            payload = response.json()
            error = payload.get("error") or {}
            message = error.get("message", "Metadata validation failed")
            validation_errors = error.get("validationErrors", [])
            raise MetadataValidationError(message, validation_errors)

        # Any other non-2xx (404/409/5xx/...) is a hard failure — surface it
        # instead of fabricating a success result from an error body.
        if not 200 <= response.status_code < 300:
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except Exception:
                detail = ""
            msg = (
                f"Asset metadata update failed for {asset_id!r} with status {response.status_code}."
            )
            if detail:
                msg = f"{msg} {detail}"
            raise RuntimeError(msg)

        # On success (200), unwrap the {"data": {...}} envelope and translate
        # camelCase → snake_case keys.
        payload = response.json()
        data = payload.get("data") or {}
        return {
            "asset_id": data.get("assetId", asset_id),
            "compliance_status": data.get("complianceStatus"),
            "validation_errors": data.get("validationErrors", []),
        }

    # ------------------------------------------------------------------
    # EmbeddingSet provenance
    # ------------------------------------------------------------------

    def _service_post(self, path: str, body: dict[str, Any], action: str) -> dict[str, Any]:
        """POST to the Asset Service and unwrap the ``{data}`` envelope.

        Shared plumbing for the EmbeddingSet calls: requires the wired
        ``http_client`` + ``ASSET_SERVICE_URL`` (same contract as
        :meth:`update_metadata`), surfaces non-2xx as ``RuntimeError`` with
        the service's message, and returns the raw camelCase ``data`` dict.
        """
        import os

        if self._http_client is None:
            raise RuntimeError(
                f"AssetAccessor.{action} requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            raise RuntimeError(
                f"AssetAccessor.{action} requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL "
                "environment variable."
            )
        response = self._http_client.post(f"{base_url.rstrip('/')}{path}", json=body)
        if response.status_code == 409:
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except Exception:
                detail = ""
            raise EmbeddingSetAlreadyFinalizedError(
                detail or f"Asset Service {action} conflicted (409)"
            )
        if not 200 <= response.status_code < 300:
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except Exception:
                detail = ""
            msg = f"Asset Service {action} failed with status {response.status_code}."
            if detail:
                msg = f"{msg} {detail}"
            raise RuntimeError(msg)
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------
    # Storage tiering
    # ------------------------------------------------------------------

    def _tiering_call(self, method: str, path: str, body: dict[str, Any] | None, action: str):
        import os

        if self._http_client is None:
            raise RuntimeError(
                f"AssetAccessor.{action} requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            raise RuntimeError(
                f"AssetAccessor.{action} requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL "
                "environment variable."
            )
        url = f"{base_url.rstrip('/')}{path}"
        response = (
            self._http_client.get(url)
            if method == "GET"
            else self._http_client.post(url, json=body or {})
        )
        status = int(getattr(response, "status_code", 0) or 0)
        if 200 <= status < 300:
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            return data if isinstance(data, dict) else {}
        try:
            error = (response.json() or {}).get("error") or {}
        except Exception:
            error = {}
        code = str(error.get("code") or f"HTTP_{status}")
        detail = str(error.get("message") or f"HTTP {status}")
        if status >= 500:
            raise RuntimeError(f"Asset Service {action} failed with status {status}. {detail}")
        raise StorageTierRefusedError(
            f"Asset Service refused {action} ({code}): {detail}",
            code=code,
            details=dict(error.get("details") or {}),
        )

    def get_storage(self, asset_id: str) -> dict[str, Any]:
        """``GET /v1/assets/{id}/storage``: per-representation class, tier and readability."""
        return self._tiering_call("GET", f"/v1/assets/{asset_id}/storage", None, "get_storage")

    def request_tier(
        self,
        asset_id: str,
        *,
        representation_id: str | None = None,
        tier: str | None = None,
        storage_class: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Move an asset's (or one representation's) bytes to a storage tier or class.

        ``POST /v1/assets/{id}/tier`` or ``…/representations/{rep}/tier`` with exactly one
        of ``tier`` (``online`` / ``nearline`` / ``offline``) or ``storage_class``. Returns
        the per-item outcomes (``queued`` / ``already_in_class`` / ``refused`` with a
        reason). Raises :class:`StorageTierRefusedError` when the request as a whole is
        refused (a 4xx), ``RuntimeError`` on a 5xx.
        """
        if bool(tier) == bool(storage_class):
            raise ValueError("name exactly one of tier or storage_class")
        body: dict[str, Any] = {"dryRun": dry_run}
        if tier:
            body["tier"] = tier
        else:
            body["storageClass"] = storage_class
        path = f"/v1/assets/{asset_id}/tier"
        if representation_id:
            path = f"/v1/assets/{asset_id}/representations/{representation_id}/tier"
        return self._tiering_call("POST", path, body, "request_tier")

    def request_bulk_tier(
        self,
        *,
        request_id: str,
        items: list[dict[str, Any]],
        tier: str | None = None,
        storage_class: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """``POST /v1/assets/bulk/tier``: many assets or representations in one request.

        ``request_id`` makes the call idempotent: the same id returns the existing bulk.
        """
        if bool(tier) == bool(storage_class):
            raise ValueError("name exactly one of tier or storage_class")
        body: dict[str, Any] = {
            "requestId": request_id,
            "items": items,
            "dryRun": dry_run,
        }
        if tier:
            body["tier"] = tier
        else:
            body["storageClass"] = storage_class
        return self._tiering_call("POST", "/v1/assets/bulk/tier", body, "request_bulk_tier")

    def get_bulk_tier(self, bulk_id: str) -> dict[str, Any]:
        """``GET /v1/assets/bulk/tier/{id}``: the bulk's per-item outcomes."""
        return self._tiering_call("GET", f"/v1/assets/bulk/tier/{bulk_id}", None, "get_bulk_tier")

    def request_retrieval(
        self,
        asset_id: str,
        representation_id: str,
        *,
        retrieval_tier: str | None = None,
        days: int | None = None,
    ) -> dict[str, Any]:
        """Make an offline representation readable for ``days`` at ``retrieval_tier``.

        ``POST /v1/assets/{id}/representations/{rep}/retrieve``. Returns the request
        (``status: requested`` with ``requestId`` and ``estimatedWaitMinutes``) or
        ``status: already_readable`` when nothing needs retrieving. Raises
        :class:`StorageTierRefusedError` on a refusal.
        """
        body: dict[str, Any] = {}
        if retrieval_tier:
            body["retrievalTier"] = retrieval_tier
        if days is not None:
            body["days"] = int(days)
        return self._tiering_call(
            "POST",
            f"/v1/assets/{asset_id}/representations/{representation_id}/retrieve",
            body,
            "request_retrieval",
        )

    def ensure_readable(
        self,
        asset_id: str,
        representation_id: str,
        *,
        retrieval_tier: str | None = None,
        days: int | None = None,
    ) -> dict[str, Any]:
        """The representation's storage facts if readable, else the retrieval just asked for.

        Returns ``{"readable": True, "representation": …}`` when the bytes answer a plain
        read now, and ``{"readable": False, "request": …}`` after posting a retrieval
        (``request["requestId"]`` is what a task-token node parks on).
        """
        storage = self.get_storage(asset_id)
        rep = next(
            (
                r
                for r in storage.get("representations") or []
                if r.get("representationId") == representation_id
            ),
            None,
        )
        if rep is None:
            raise AssetNotFoundError(tenant_id=self.tenant_id, asset_id=asset_id)
        if rep.get("readability") in ("readable", "retrieved"):
            return {"readable": True, "representation": rep}
        request = self.request_retrieval(
            asset_id, representation_id, retrieval_tier=retrieval_tier, days=days
        )
        if request.get("status") == "already_readable":
            return {"readable": True, "representation": rep, "request": request}
        return {"readable": False, "representation": rep, "request": request}

    def create_embedding_set(
        self,
        asset_id: str,
        *,
        model_id: str,
        model_version: str,
        representation_id: str = "",
        version: int | None = None,
        sampling: dict[str, Any] | None = None,
        manifest_uri: str = "",
        expected_chunk_count: int = 0,
        execution_id: str = "",
        map_run_id: str = "",
    ) -> dict[str, Any]:
        """Register (or deterministically supersede) an EmbeddingSet.

        The server derives ``embedding_set_id`` from the source + model +
        sampling — the same digest
        :func:`medialake_node_core.embedding_set_helpers.compute_embedding_set_id`
        computes, so a caller may pre-compute it for keys/logging.

        Returns:
            ``{"embedding_set_id": str, "status": str}``.
        """
        data = self._service_post(
            f"/v1/assets/{asset_id}/embedding-sets",
            {
                "representation_id": representation_id,
                "version": version,
                "model_id": model_id,
                "model_version": model_version,
                "sampling": sampling or {},
                "manifest_uri": manifest_uri,
                "expected_chunk_count": int(expected_chunk_count),
                "execution_id": execution_id,
                "map_run_id": map_run_id,
            },
            "create_embedding_set",
        )
        return {
            "embedding_set_id": data.get("embeddingSetId", ""),
            "status": data.get("status", ""),
        }

    def finalize_embedding_set(
        self,
        asset_id: str,
        embedding_set_id: str,
        *,
        status: str,
        accounted_chunk_count: int,
        vector_count: int,
        failure_reason: str = "",
        produced_by: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write the EmbeddingSet's single readiness transition.

        ``produced_by`` (``{"runId", "contributions"}``, see
        :func:`medialake_node_core.provenance.produced_by`) is the set's provenance:
        the finalizing run and the embedding model's invocations. The Asset
        Service verifies the run and stamps the set.

        ``status`` is ``"ready"`` or ``"failed"``; ``ready`` requires every
        expected chunk accounted for server-side. A duplicate finalize is a
        409 from the service and surfaces here as ``RuntimeError`` — readiness
        is written exactly once.

        Returns:
            ``{"embedding_set_id": str, "status": str, "vector_count": int}``.
        """
        data = self._service_post(
            f"/v1/assets/{asset_id}/embedding-sets/{embedding_set_id}/finalize",
            {
                "status": status,
                "accounted_chunk_count": int(accounted_chunk_count),
                "vector_count": int(vector_count),
                "failure_reason": failure_reason,
                **({"producedBy": produced_by} if produced_by else {}),
            },
            "finalize_embedding_set",
        )
        return {
            "embedding_set_id": data.get("embeddingSetId", embedding_set_id),
            "status": data.get("status", ""),
            "vector_count": int(data.get("vectorCount", 0) or 0),
        }

    def find_representation(
        self,
        asset_id: str,
        *,
        purpose: str,
    ) -> str | None:
        """Look up the first representation id that serves a given purpose.

        Calls ``GET /v1/assets/{asset_id}``, unwraps the ``data`` envelope,
        and iterates ``data["representations"]`` returning the
        ``representationId`` of the first entry whose ``purposes`` list
        contains ``purpose``.

        Args:
            asset_id: The asset to inspect.
            purpose: The purpose tag to search for (e.g. ``"source_original"``,
                ``"editing_proxy"``).

        Returns:
            The ``representationId`` string of the first matching
            representation, or ``None`` when no representation serves the
            requested purpose.

        Raises:
            RuntimeError: If the accessor was not configured with an
                ``http_client`` or ``asset_service_url``.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.find_representation requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.find_representation requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)

        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}"

        response = self._http_client.get(endpoint)

        # A non-200 (404/500/...) is a lookup failure, not "no representation
        # serves this purpose".  Surface it so the http_client's retry/error
        # handling still applies instead of masking it as ``None``.
        if response.status_code != 200:
            msg = f"Asset lookup failed for {asset_id!r} with status {response.status_code}."
            raise RuntimeError(msg)

        # Unwrap the {"data": {...}} envelope (camelCase, by_alias=True from the
        # Asset Service).
        payload = response.json()
        data = payload.get("data") or {}

        for rep in data.get("representations", []):
            if purpose in rep.get("purposes", []):
                return rep.get("representationId")

        return None

    def list_representations(self, asset_id: str) -> list[dict[str, Any]]:
        """Every representation on the asset, as the Asset Service reports them.

        Calls ``GET /v1/assets/{asset_id}`` and returns ``data["representations"]``
        verbatim (camelCase wire shape: ``representationId``, ``purposes``,
        ``version``, ``technical``, ``derivedFrom``, ``components[].locations[]``).
        For a node that must decide whether a derivative already exists — by id,
        purpose, technical profile AND lineage — one read of the tree answers all
        four questions; :meth:`find_representation` answers only the purpose one.

        Raises:
            RuntimeError: No client / base URL.
            ServiceCallError: A non-2xx from the service (typed, see
                :mod:`medialake_node_core.service_errors`). A lookup failure is not
                "no representations".
        """
        data = self._call("GET", f"/v1/assets/{asset_id}", action="list_representations") or {}
        reps = data.get("representations") or []
        return [rep for rep in reps if isinstance(rep, dict)]

    # ------------------------------------------------------------------
    # Service calls with typed errors, and the asset state, lookup and comment calls
    # ------------------------------------------------------------------

    def _call(
        self,
        method: str,
        path: str,
        *,
        action: str,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        none_on_404: bool = False,
    ) -> dict[str, Any] | None:
        """One JSON call to the Asset Service; the ``data`` object back.

        A non-2xx answer raises a :class:`~medialake_node_core.service_errors.ServiceCallError`
        subclass carrying ``status_code``, ``code`` and ``details``; the runtime retries
        only a 5xx, a 408 or a 429. With ``none_on_404`` a 404 returns ``None`` instead.
        """
        status, data = self._request(
            method, path, action=action, body=body, params=params, none_on_404=none_on_404
        )
        if status == 404 and none_on_404:
            return None
        return data if isinstance(data, dict) else {}

    def _request(
        self,
        method: str,
        path: str,
        *,
        action: str,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        none_on_404: bool = False,
    ) -> tuple[int, Any]:
        """:meth:`_call` with the status kept and ``data`` returned whatever its shape.

        Returns ``(status, data)``; ``(404, None)`` on a 404 with ``none_on_404``.
        """
        import os

        if self._http_client is None:
            msg = (
                f"AssetAccessor.{action} requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)
        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                f"AssetAccessor.{action} requires an asset_service_url; pass one via "
                "asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)
        send = getattr(self._http_client, method.lower())
        kwargs: dict[str, Any] = {}
        if body is not None:
            kwargs["json"] = body
        if params:
            kwargs["params"] = params
        response = send(f"{base_url.rstrip('/')}{path}", **kwargs)
        status = int(getattr(response, "status_code", 0) or 0)
        if 200 <= status < 300:
            payload = response.json()
            return status, payload.get("data") if isinstance(payload, dict) else None
        if status == 404 and none_on_404:
            return status, None
        raise error_for_response(response, service="Asset Service", action=action)

    def read_asset(self, asset_id: str) -> dict[str, Any]:
        """The full asset (``GET /v1/assets/{id}``): lifecycle, ``rev`` and representations.

        Not ``?fields=core``: that read answers 404 for a trashed asset, and ``restore``
        needs the ``rev`` of a trashed asset. Raises ``ServiceRefusedError`` (404) when
        the asset does not exist.
        """
        return self._call("GET", f"/v1/assets/{asset_id}", action="read_asset") or {}

    def read_asset_metadata(self, asset_id: str) -> dict[str, Any]:
        """Every namespace of the asset's metadata (``GET /v1/assets/{id}/metadata``).

        Values are returned as stored (keys inside ``metadata`` are not camelCased).
        """
        return (
            self._call("GET", f"/v1/assets/{asset_id}/metadata", action="read_asset_metadata") or {}
        )

    def archive_asset(
        self, asset_id: str, *, expected_rev: int, reason: str | None = None
    ) -> dict[str, Any]:
        """``POST /v1/assets/{id}/archive``. A stale rev is ``REVISION_CONFLICT`` (409)."""
        body: dict[str, Any] = {"expectedRev": expected_rev}
        if reason:
            body["reason"] = reason
        return (
            self._call("POST", f"/v1/assets/{asset_id}/archive", action="archive_asset", body=body)
            or {}
        )

    def unarchive_asset(self, asset_id: str, *, expected_rev: int) -> dict[str, Any]:
        """``POST /v1/assets/{id}/unarchive``."""
        return (
            self._call(
                "POST",
                f"/v1/assets/{asset_id}/unarchive",
                action="unarchive_asset",
                body={"expectedRev": expected_rev},
            )
            or {}
        )

    def restore_asset(self, asset_id: str, *, expected_rev: int) -> dict[str, Any]:
        """``POST /v1/assets/{id}/restore``: bring a trashed asset back."""
        return (
            self._call(
                "POST",
                f"/v1/assets/{asset_id}/restore",
                action="restore_asset",
                body={"expectedRev": expected_rev},
            )
            or {}
        )

    def bulk_trash(
        self, items: list[dict[str, Any]], *, reason: str | None = None
    ) -> dict[str, Any]:
        """``POST /v1/assets/bulk/trash``: ``items`` is ``[{"assetId", "expectedRev"}]``.

        The service takes at most 500 and answers 200 with ``results[]`` (``result`` is
        ``deleted``, ``notFound``, ``rejected`` or ``notAttempted``, with a ``code``) and
        the totals. A refused item is a result, not an exception.
        """
        body: dict[str, Any] = {"items": items}
        if reason:
            body["reason"] = reason
        return self._call("POST", "/v1/assets/bulk/trash", action="bulk_trash", body=body) or {}

    def remove_representation(
        self,
        asset_id: str,
        representation_id: str,
        *,
        expected_rev: int,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Remove a representation for good (wire contract C3).

        ``POST /v1/assets/{id}/representations/{rep}/remove``; answers
        ``{assetId, representationId, rev}``. A refusal is 409 ``REPRESENTATION_NOT_REMOVABLE``
        with ``details["reason"]`` one of ``source_original``, ``connector_storage``,
        ``asset_state``.
        """
        body: dict[str, Any] = {"expectedRev": expected_rev}
        if reason:
            body["reason"] = reason
        return (
            self._call(
                "POST",
                f"/v1/assets/{asset_id}/representations/{representation_id}/remove",
                action="remove_representation",
                body=body,
            )
            or {}
        )

    def find_by_checksum(
        self, value: str, *, algorithm: str = "CRC64NVME"
    ) -> dict[str, Any] | None:
        """``GET /v1/assets/by-checksum``: ``{assetId, representationId, componentId}`` or ``None``."""
        return self._call(
            "GET",
            "/v1/assets/by-checksum",
            action="find_by_checksum",
            params={"algorithm": algorithm, "value": value},
            none_on_404=True,
        )

    def find_by_location(self, root_id: str, key: str) -> dict[str, Any] | None:
        """``GET /v1/assets/by-location``: the asset at a storage root and key, or ``None``.

        A quarantined duplicate answers ``{"assetId": None, "pendingReview": True, ...}``.
        An unknown root is a 422 (``ServiceRefusedError``).
        """
        return self._call(
            "GET",
            "/v1/assets/by-location",
            action="find_by_location",
            params={"rootId": root_id, "key": key},
            none_on_404=True,
        )

    def find_by_identifier(self, scope: str, value: str) -> list[str] | None:
        """Asset ids that carry ``value`` in identifier ``scope``, or ``None`` on a 404.

        One value of ``POST /v1/assets/identifiers/lookup``; for many values use
        :meth:`lookup_identifiers`. ``[]`` means the route answered and nothing carries it.
        """
        data = self._call(
            "POST",
            "/v1/assets/identifiers/lookup",
            action="find_by_identifier",
            body={"scope": scope, "values": [value]},
            none_on_404=True,
        )
        if data is None:
            return None
        for result in data.get("results") or []:
            if isinstance(result, dict):
                return [str(a) for a in result.get("assetIds") or []]
        return []

    def create_comment(
        self,
        asset_id: str,
        *,
        body: str,
        subject: dict[str, Any] | None = None,
        parent_comment_id: str | None = None,
        mentions: list[dict[str, str]] | None = None,
        idempotency_key: str | None = None,
        author_label: str | None = None,
    ) -> dict[str, Any]:
        """``POST /v1/assets/{id}/comments`` (wire contract C4); the comment back (201).

        ``idempotency_key`` (at most 128 characters) makes a retry return the first
        comment. ``author_label`` (at most 120, service callers only) is shown as the
        author. ``mentions`` is ``[{"kind": "user" | "team", "id": ...}]``.
        """
        payload: dict[str, Any] = {"body": body}
        if subject:
            payload["subject"] = subject
        if parent_comment_id:
            payload["parentCommentId"] = parent_comment_id
        if mentions:
            payload["mentions"] = mentions
        if idempotency_key:
            payload["idempotencyKey"] = idempotency_key
        if author_label:
            payload["authorLabel"] = author_label
        return (
            self._call(
                "POST", f"/v1/assets/{asset_id}/comments", action="create_comment", body=payload
            )
            or {}
        )

    # ------------------------------------------------------------------
    # Holds, share links and relationship removal (pipeline service nodes, phase 3)
    # ------------------------------------------------------------------

    def list_holds(self, asset_id: str) -> dict[str, Any]:
        """``GET /v1/assets/{id}/holds``: ``{assetId, rev, holds[], history[]?}``.

        ``rev`` is the ``expectedRev`` :meth:`place_hold` needs. ``history`` and each hold's
        ``reason`` and ``reference`` are returned only to a caller holding ``assets:hold``.
        """
        return self._call("GET", f"/v1/assets/{asset_id}/holds", action="list_holds") or {}

    def place_hold(
        self,
        asset_id: str,
        *,
        hold_id: str,
        kind: str,
        reason: str,
        expected_rev: int,
        reference: str | None = None,
    ) -> dict[str, Any]:
        """``POST /v1/assets/{id}/holds``; the lifecycle view back with ``changed``.

        ``hold_id`` (1 to 64 letters, digits, ``_`` or ``-``) is the idempotency key: the
        same hold twice answers ``changed: false``. ``reason`` is 1 to 1024 characters and
        ``reference`` at most 512 (checked by the route). A stale ``expected_rev`` (409
        ``REVISION_CONFLICT``) is retried once with the ``rev`` :meth:`list_holds` reads;
        a second conflict raises.
        """
        payload: dict[str, Any] = {
            "holdId": hold_id,
            "kind": kind,
            "reason": reason,
            "expectedRev": expected_rev,
        }
        if reference:
            payload["reference"] = reference
        try:
            data = self._call(
                "POST", f"/v1/assets/{asset_id}/holds", action="place_hold", body=payload
            )
        except ServiceRefusedError as exc:
            if exc.status_code != 409 or exc.code != _REVISION_CONFLICT:
                raise
            # Another writer moved the asset on: read the new rev and try once more.
            payload = {**payload, "expectedRev": self.list_holds(asset_id).get("rev")}
            data = self._call(
                "POST", f"/v1/assets/{asset_id}/holds", action="place_hold", body=payload
            )
        return data or {}

    def list_share_links(self, asset_id: str) -> list[dict[str, Any]]:
        """``GET /v1/assets/{id}/share-links``: the links marked active.

        An expired link is still listed as active; read ``expiresAt`` (epoch seconds).
        """
        _, data = self._request(
            "GET", f"/v1/assets/{asset_id}/share-links", action="list_share_links"
        )
        # json_response wraps a list as {"items": [...]}.
        items = data.get("items") if isinstance(data, dict) else None
        return [link for link in items or [] if isinstance(link, dict)]

    def create_share_link(
        self,
        asset_id: str,
        *,
        expires_in_hours: int,
        idempotency_key: str,
        pipeline_id: str,
        allow_download: bool = False,
        subject: dict[str, Any] | None = None,
    ) -> ShareLinkCreation:
        """``POST /v1/assets/{id}/share-links`` as a pipeline (a service caller).

        Expiry is required, download is off unless asked, and ``idempotency_key`` (1 to
        128 characters) makes a retry return the first link: 200 is that replay
        (``created=False``), 201 a new link. A lost write race (409 ``CONFLICT``) is
        tried once more with the same key. ``pipeline_id`` is stored on the link, which
        is how a pipeline finds its own links again. ``subject`` is this asset by default,
        or a segment of it in the canonical ref shape.

        Raises:
            NodePermanentError: a bad expiry, key or pipeline id (nothing is sent).
            ServiceCallError: the route refused or failed.
        """
        if (
            isinstance(expires_in_hours, bool)
            or not isinstance(expires_in_hours, int)
            or expires_in_hours < 1
        ):
            raise NodePermanentError("A share link needs expires_in_hours of at least 1.")
        if not idempotency_key or len(idempotency_key) > 128:
            raise NodePermanentError(
                "A share link needs an idempotency key of 1 to 128 characters."
            )
        if not pipeline_id:
            raise NodePermanentError("A share link made by a pipeline needs its pipeline id.")
        payload: dict[str, Any] = {
            "expiresInHours": expires_in_hours,
            "allowDownload": bool(allow_download),
            "idempotencyKey": idempotency_key,
            "pipelineId": pipeline_id,
        }
        if subject:
            payload["subject"] = subject
        status, data = self._once_more_on_lost_race(
            lambda: self._request(
                "POST",
                f"/v1/assets/{asset_id}/share-links",
                action="create_share_link",
                body=payload,
            )
        )
        return ShareLinkCreation(link=data if isinstance(data, dict) else {}, created=status == 201)

    def revoke_share_link(self, asset_id: str, link_id: str) -> bool:
        """``DELETE /v1/assets/{id}/share-links/{link}``: ``True`` when revoked, ``False``
        on a 404 (the link, or the asset, is gone). A lost write race (409 ``CONFLICT``)
        is tried once more."""
        data = self._once_more_on_lost_race(
            lambda: self._call(
                "DELETE",
                f"/v1/assets/{asset_id}/share-links/{link_id}",
                action="revoke_share_link",
                none_on_404=True,
            )
        )
        return data is not None

    @staticmethod
    def _once_more_on_lost_race(send: Callable[[], _T]) -> _T:
        """Run ``send``; on 409 ``CONFLICT`` (the route lost its write race twice) run it
        once more. The route re-reads the links each time, so a repeat is safe."""
        try:
            return send()
        except ServiceRefusedError as exc:
            if exc.status_code != 409 or exc.code != _WRITE_CONFLICT:
                raise
            return send()

    def list_relationships(
        self, asset_id: str, *, relationship_type: str | None = None
    ) -> list[dict[str, Any]]:
        """The asset's outgoing edges (``GET /v1/assets/{id}/relationships``).

        Each edge is ``{relationshipId, sourceAssetId, targetAssetId, type, metadata}``
        plus ``producer`` when a producer-owned set wrote it (absent on a hand-made edge).
        """
        params = {"type": relationship_type} if relationship_type else None
        data = self._call(
            "GET",
            f"/v1/assets/{asset_id}/relationships",
            action="list_relationships",
            params=params,
        )
        return [r for r in (data or {}).get("relationships") or [] if isinstance(r, dict)]

    def remove_relationship(
        self,
        asset_id: str,
        target_asset_id: str,
        *,
        relationship_type: str,
        relationship_id: str | None = None,
    ) -> dict[str, Any] | None:
        """``DELETE /v1/assets/{id}/relationships/{target}?type=[&relationshipId=]``.

        Returns ``{sourceAssetId, targetAssetId, type, relationshipId}``, or ``None`` on a
        404 (no such edge). Several edges of the type to the target with no
        ``relationship_id`` is a 400 with no code: list the edges first
        (:meth:`list_relationships`) and pass the id.

        Raises:
            NodePermanentError: no ``relationship_type`` (nothing is sent).
            ServiceCallError: any other non-2xx answer.
        """
        if not relationship_type:
            raise NodePermanentError("Removing an asset relationship needs its type.")
        params = {"type": relationship_type}
        if relationship_id:
            params["relationshipId"] = relationship_id
        return self._call(
            "DELETE",
            f"/v1/assets/{asset_id}/relationships/{target_asset_id}",
            action="remove_relationship",
            params=params,
            none_on_404=True,
        )

    # ------------------------------------------------------------------
    # Asset identifiers and producer-owned relationship sets
    #
    # ------------------------------------------------------------------

    def _asset_service_call(
        self, method: str, path: str, body: dict[str, Any], action: str
    ) -> dict:
        """One JSON call to the Asset Service; ``data`` back, or ``RuntimeError``.

        A failure is never read as an empty answer: a lookup that failed is not "no asset
        carries this name", and a set write that failed is not "nothing changed".
        """
        import os

        if self._http_client is None:
            msg = (
                f"AssetAccessor.{action} requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)
        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                f"AssetAccessor.{action} requires an asset_service_url; pass one via "
                "asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)
        endpoint = f"{base_url.rstrip('/')}/v1/{path.lstrip('/')}"
        send = self._http_client.put if method == "PUT" else self._http_client.post
        response = send(endpoint, json=body)
        if not 200 <= response.status_code < 300:
            try:
                error = (response.json() or {}).get("error") or {}
            except ValueError:
                error = {}
            detail = error.get("message") if isinstance(error, dict) else None
            msg = f"{action} failed with status {response.status_code}" + (
                f": {detail}" if detail else "."
            )
            raise RuntimeError(msg)
        return (response.json() or {}).get("data") or {}

    def lookup_identifiers(self, scope: str, values: list[str]) -> dict[str, list[str]]:
        """Which live assets carry each value of ``scope`` (``POST /assets/identifiers/lookup``).

        Values match normalised (trimmed, case-folded) on the service. Returns
        ``{value: [asset ids]}`` keyed by each value exactly as given — an empty list for a
        value nothing carries, several ids for a value several assets share (a reel name
        repeats across shoots). Batched 500 values a call.
        """
        # The service strips request strings, so it answers " A001 " as "A001": send the
        # stripped form and map each answer back to every spelling that produced it.
        asked = [v for v in dict.fromkeys(values) if str(v).strip()]
        distinct = list(dict.fromkeys(str(v).strip() for v in asked))
        answered: dict[str, list[str]] = {}
        for start in range(0, len(distinct), 500):
            data = self._asset_service_call(
                "POST",
                "assets/identifiers/lookup",
                {"scope": scope, "values": distinct[start : start + 500]},
                "lookup_identifiers",
            )
            for result in data.get("results") or []:
                if isinstance(result, dict):
                    answered[str(result.get("value"))] = [
                        str(a) for a in result.get("assetIds") or []
                    ]
        return {v: list(answered.get(str(v).strip(), [])) for v in asked}

    def put_identifiers(
        self, asset_id: str, identifiers: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        """Replace the values of each scope named (``PUT /assets/{id}/identifiers``).

        Returns every identifier the asset carries afterwards, by scope.
        """
        data = self._asset_service_call(
            "PUT",
            f"assets/{asset_id}/identifiers",
            {"identifiers": identifiers},
            "put_identifiers",
        )
        return dict(data.get("identifiers") or {})

    def _asset_service_get(self, path: str, action: str) -> dict[str, Any]:
        """One ``GET`` to the Asset Service; ``data`` back, or ``RuntimeError``.

        A non-200 is a lookup failure and is never read as an empty answer.
        """
        import os

        if self._http_client is None:
            msg = (
                f"AssetAccessor.{action} requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)
        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                f"AssetAccessor.{action} requires an asset_service_url; pass one via "
                "asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)
        response = self._http_client.get(f"{base_url.rstrip('/')}/v1/{path.lstrip('/')}")
        if response.status_code != 200:
            msg = f"{action} failed for {path!r} with status {response.status_code}."
            raise RuntimeError(msg)
        data = (response.json() or {}).get("data")
        return data if isinstance(data, dict) else {}

    def get_identifiers(self, asset_id: str) -> dict[str, list[str]]:
        """Every identifier the asset carries, by scope (``GET /assets/{id}/identifiers``).

        ``{"clip-name": ["A001C003"], "filename": ["A001C003.MOV"], "reel": ["A001"]}``, the
        values as they were written. A scope the asset does not carry is absent.
        """
        data = self._asset_service_get(f"assets/{asset_id}/identifiers", "get_identifiers")
        found = data.get("identifiers")
        if not isinstance(found, dict):
            return {}
        return {
            str(scope): [str(v) for v in values if str(v).strip()]
            for scope, values in found.items()
            if isinstance(values, list)
        }

    def get_asset_detail(self, asset_id: str) -> dict[str, Any]:
        """The asset as ``GET /assets/{id}`` returns it: title, type, metadata by namespace
        and its representations. One call for a node that needs several of these;
        :func:`duration_seconds_of` reads the duration out of the answer.
        """
        return self._asset_service_get(f"assets/{asset_id}", "get_asset_detail")

    def put_relationship_set(
        self,
        asset_id: str,
        *,
        relationship_type: str,
        producer: str,
        edges: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Make the asset's ``relationship_type`` edges from ``producer`` exactly ``edges``
        (``PUT /assets/{id}/relationship-sets``) — each ``{"targetAssetId", "metadata"}``.

        Returns the counts ``{created, updated, unchanged, removed}`` and the ids. A redrive
        of the same edges changes nothing.
        """
        return self._asset_service_call(
            "PUT",
            f"assets/{asset_id}/relationship-sets",
            {"type": relationship_type, "producer": producer, "edges": edges},
            "put_relationship_set",
        )

    def get_duration_seconds(self, asset_id: str) -> float | None:
        """Return the asset's probed media duration in seconds, if known.

        Calls ``GET /v1/assets/{asset_id}`` and reads the ``duration`` field of the
        ``technical.general`` namespace off the asset's metadata (the block's own field name:
        the source file's MediaInfo ``general.duration_seconds`` fills it) — the SAME value
        the Asset Service validates segment time ranges against.

        Segment producers need it because model-reported timings routinely
        overshoot the media by a few hundredths of a second (Whisper-family
        transcribers in particular), and a segment batch is validated
        all-or-nothing: one cue ending past the asset's duration rejects the
        entire transcript. Knowing the bound lets a producer clamp instead.

        **Falls back to the representations' own technical blocks** when that
        metadata namespace carries no duration. Not every ingest path writes
        it — a video ingested through the default pipeline can arrive with
        ``metadata == {}`` while both its ``source/original`` (nested under
        ``technical.video[]``, as MediaInfo reports it) and its
        ``proxy/viewing`` (flat) record ``durationSeconds``. Reading only the
        namespace answered "unknown" for assets whose duration is plainly
        recorded, which is an under-read rather than a safe default: it is what
        made `frame-extract-plan` refuse to plan for a fully-probed asset.

        The namespace stays FIRST, so any caller that has it today gets exactly
        the value it got before — the fallback only fires where this method
        previously returned ``None``. ``source/original`` is preferred over
        derived representations because it is the asset's own duration; a
        transcode's rounding is a property of the transcode.

        Args:
            asset_id: The asset to inspect.

        Returns:
            The duration in seconds, or ``None`` when neither the metadata
            namespace nor any representation reports one (in which case the
            Asset Service also skips its upper-bound check, so there is nothing
            to clamp against).

        Raises:
            RuntimeError: If the accessor was not configured with an
                ``http_client`` or ``asset_service_url``, or the lookup failed.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.get_duration_seconds requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.get_duration_seconds requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL "
                "environment variable."
            )
            raise RuntimeError(msg)

        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}"
        response = self._http_client.get(endpoint)
        # Mirrors find_representation: a non-200 is a lookup failure, not
        # "this asset has no duration" — never mask it as None, or a caller
        # would silently skip a clamp it needed.
        if response.status_code != 200:
            msg = f"Asset lookup failed for {asset_id!r} with status {response.status_code}."
            raise RuntimeError(msg)

        payload = response.json()
        return duration_seconds_of(payload.get("data") or {})

    def get_metadata(self, asset_id: str, namespace: str | None = None) -> dict[str, Any]:
        """Return the asset's resolved metadata, or a single namespace subset.

        Calls ``GET /v1/assets/{asset_id}`` and reads the ``data.metadata`` map
        — the SAME production-resolved namespace payloads the asset detail view
        renders. A node that needs a pointer another pipeline stashed on the
        asset (e.g. an external step wrote ``diarization.diarizationOutputBucket``
        / ``diarizationTranscriptKey``) reads it here instead of having the
        location hand-passed through the trigger payload — the ``{{assets.*}}``
        resolver namespace is not yet implemented, so this is the supported way
        for a node to reach asset metadata.

        **Keys come back camelCase, not as stored.** The write path persists
        business fields ``snake_case`` (``diarization_output_bucket`` lands in
        ``META#CORE``), but this response is the Asset Service's API JSON, so the
        namespace payload keys arrive camelCased (``diarizationOutputBucket``).
        Callers doing an exact-key lookup — e.g. the ``load-output`` node's
        ``bucketField`` / ``keyField`` — must therefore be configured with the
        camelCase spelling; a ``snake_case`` field name silently resolves to
        nothing and the node fails with "fields that exist (available: ...)".
        Verified against a real run: the error path reported
        ``['diarizationOutputBucket', 'diarizationOutputUri', ...]``.

        Args:
            asset_id: The asset to inspect.
            namespace: When given, return only ``data.metadata[namespace]``
                (an empty dict when that namespace is absent). When ``None``,
                return the whole ``data.metadata`` map.

        Returns:
            The requested metadata dict (possibly empty). Never ``None``.

        Raises:
            RuntimeError: If the accessor was not configured with an
                ``http_client`` or ``asset_service_url``, or the lookup failed.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.get_metadata requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.get_metadata requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL "
                "environment variable."
            )
            raise RuntimeError(msg)

        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}"
        response = self._http_client.get(endpoint)
        # Mirrors get_duration_seconds: a non-200 is a lookup failure, never
        # masked as "no metadata" — a caller relying on a stashed pointer must
        # see the failure rather than a silent empty result.
        if response.status_code != 200:
            msg = f"Asset lookup failed for {asset_id!r} with status {response.status_code}."
            raise RuntimeError(msg)

        payload = response.json()
        data = payload.get("data") or {}
        metadata = data.get("metadata") or {}
        if not isinstance(metadata, dict):
            return {}
        if namespace:
            ns = metadata.get(namespace)
            return ns if isinstance(ns, dict) else {}
        return metadata

    def list_segments(
        self,
        asset_id: str,
        namespace: str,
        *,
        alias: str = "production",
        version: int | None = None,
        page_size: int = 500,
        max_rows: int = 20000,
        from_ms: int | None = None,
        to_ms: int | None = None,
        pending: int | None = None,
    ) -> list[dict[str, Any]]:
        """The rows of one segment lane, following the service's cursor.

        ``version`` reads one PINNED version instead of through the alias (the route's
        ``version=`` parameter, mutually exclusive with ``alias``). A consumer that was
        handed "render version 4" must read version 4 even if the alias moved since.

        Calls ``GET /v1/assets/{asset_id}/segments?namespace=&alias=``. ``from_ms``/``to_ms``
        (ms relative to the asset's timeline start) read a range — REQUIRED on a live or
        long lane, which refuses a whole-lane read with 400; ``pending`` reads production
        with that pending version applied (``alias="candidate"`` is the newest pending
        version). Rows come back
        as the service projects them: ``timeRange`` (OTIO ``start_time``/``duration`` as
        ``{value, rate}``) and ``payload`` keyed by the lane schema's own field names
        (the route preserves both subtrees' keys).

        A lane the asset does not carry is ``[]``, not an error: "no transcript yet" is
        a state the caller decides about (``failOnEmpty``). Any other non-200 raises, so
        a failed lookup is never read as an empty lane. ``max_rows`` bounds the read so
        a runaway cursor ends in a clear error rather than an unbounded loop.
        """
        import os
        from urllib.parse import urlencode

        if self._http_client is None:
            raise RuntimeError("AssetAccessor.list_segments requires an http_client.")
        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            raise RuntimeError("AssetAccessor.list_segments requires an asset_service_url.")
        if alias not in ("production", "candidate"):
            raise ValueError("alias must be 'production' or 'candidate'")
        if version is not None and (isinstance(version, bool) or int(version) < 1):
            raise ValueError("version must be a positive integer")

        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params = {"namespace": namespace, "limit": str(page_size)}
            if version is not None:
                params["version"] = str(int(version))
            else:
                params["alias"] = alias
            if from_ms is not None and to_ms is not None:
                params["fromMs"], params["toMs"] = str(int(from_ms)), str(int(to_ms))
            if pending is not None:
                params["pending"] = str(int(pending))
            if cursor:
                params["cursor"] = cursor
            endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}/segments?{urlencode(params)}"
            response = self._http_client.get(endpoint)
            if response.status_code == 404:
                return []
            if response.status_code != 200:
                msg = (
                    f"Segment lane read failed for {asset_id!r} / {namespace!r} "
                    f"with status {response.status_code}."
                )
                raise RuntimeError(msg)
            page = ((response.json() or {}).get("data") or {}).get("segments") or {}
            rows.extend(item for item in page.get("items") or [] if isinstance(item, dict))
            if len(rows) > max_rows:
                msg = f"Segment lane {namespace!r} on {asset_id!r} exceeds {max_rows} rows."
                raise RuntimeError(msg)
            cursor = (page.get("pagination") or {}).get("nextCursor")
            if not cursor:
                return rows

    def list_segment_versions(
        self,
        asset_id: str,
        namespace: str,
        *,
        appends: bool = False,
        page_size: int = 500,
        max_pages: int = 50,
    ) -> list[dict[str, Any]]:
        """One segment lane's version history, newest first, following the cursor.

        Calls ``GET /v1/assets/{asset_id}/segments/versions?namespace=``; ``appends=True``
        lists the window appends instead of the edits (the route's ``appends=true``).
        Items come back as the service projects them: ``version``, ``kind``,
        ``outcome`` (``production`` | ``pending`` | ``promoted`` | ``rejected`` …) and
        ``range`` (``{fromMs, toMs}``, relative to the asset's timeline start). A
        read-only view: what a node needs to know how far a lane has been written (the
        largest committed ``range.toMs`` is the lane's head) without a whole-lane read.

        A lane the asset does not carry is ``[]``, not an error. Any other non-200
        raises, so a failed lookup is never read as an empty history. ``max_pages``
        bounds the read so a runaway cursor ends in a clear error.
        """
        import os
        from urllib.parse import urlencode

        if self._http_client is None:
            raise RuntimeError("AssetAccessor.list_segment_versions requires an http_client.")
        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            raise RuntimeError("AssetAccessor.list_segment_versions requires an asset_service_url.")

        items: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(max_pages):
            params = {"namespace": namespace, "limit": str(page_size)}
            if appends:
                params["appends"] = "true"
            if cursor:
                params["cursor"] = cursor
            endpoint = (
                f"{base_url.rstrip('/')}/v1/assets/{asset_id}/segments/versions?{urlencode(params)}"
            )
            response = self._http_client.get(endpoint)
            if response.status_code == 404:
                return []
            if response.status_code != 200:
                msg = (
                    f"Segment lane history read failed for {asset_id!r} / {namespace!r} "
                    f"with status {response.status_code}."
                )
                raise RuntimeError(msg)
            data = (response.json() or {}).get("data") or {}
            items.extend(item for item in data.get("items") or [] if isinstance(item, dict))
            cursor = (data.get("pagination") or {}).get("nextCursor")
            if not cursor:
                return items
        msg = f"Segment lane history {namespace!r} on {asset_id!r} exceeds {max_pages} pages."
        raise RuntimeError(msg)

    def get_metadata_version(
        self, asset_id: str, namespace: str, version: int, *, max_pages: int = 20
    ) -> dict[str, Any] | None:
        """The VALUE of one exact MetaVersion of a namespace, or ``None`` if absent.

        Calls ``GET /v1/assets/{asset_id}/metadata/{ns}/versions`` (newest-first,
        cursor-paginated) and walks it until ``version`` is found. This is how a
        consumer PINS what it reads: :meth:`get_metadata` answers "current", which
        can have moved on between the trigger that named a version and the node
        that reads it; this answers "exactly the version the trigger observed".

        The value is returned as STORED — the versions route preserves the
        ``value`` subtree, so keys are the producer's snake_case spelling
        (``diarization_output_bucket``), where :meth:`get_metadata` hands back the
        camelCased mirror (``diarizationOutputBucket``). Callers that accept both
        should normalise; :func:`snake_to_camel_keys` below does so.

        Raises:
            RuntimeError: No client / base URL, or a non-200 from the service.
        """
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.get_metadata_version requires an http_client; "
                "pass one via http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.get_metadata_version requires an asset_service_url; "
                "pass one via asset_service_url= or set the ASSET_SERVICE_URL "
                "environment variable."
            )
            raise RuntimeError(msg)

        wanted = int(version)
        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}/metadata/{namespace}/versions"
        cursor: str | None = None
        for _ in range(max_pages):
            url = f"{endpoint}?limit=100" + (f"&cursor={cursor}" if cursor else "")
            response = self._http_client.get(url)
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                msg = (
                    f"Metadata version lookup failed for {asset_id!r}/{namespace!r} "
                    f"with status {response.status_code}."
                )
                raise RuntimeError(msg)
            payload = response.json() or {}
            data = payload.get("data") or {}
            items = data.get("items") if isinstance(data, dict) else None
            for row in items or []:
                if not isinstance(row, dict):
                    continue
                try:
                    if int(row.get("version", -1)) == wanted:
                        value = row.get("value")
                        return value if isinstance(value, dict) else {}
                except (TypeError, ValueError):
                    continue
            pagination = data.get("pagination") if isinstance(data, dict) else None
            cursor = (pagination or {}).get("nextCursor") if isinstance(pagination, dict) else None
            if not cursor:
                return None
        return None

    def resolve_subject(
        self,
        asset_id: str,
        *,
        accepts: list[str],
        components: str = "primary",
        constraints: dict[str, Any] | None = None,
    ) -> ResolvedSubject:
        """Resolve an asset to a representation and its components.

        Calls ``POST /v1/assets/{asset_id}/resolve``. The inventory is fetched
        WITHOUT signing; :meth:`ResolvedSubject.url` performs the one signing round
        trip on demand.

        Args:
            asset_id: The asset to resolve.
            accepts: Ordered preference list of ``type/subtype`` purposes, or bare
                types standing for all of their subtypes. The first entry with an
                eligible representation wins, and the result names which one did.
            components: ``"primary"`` for the entry-point component, ``"all"`` for
                every component of the winning representation.
            constraints: Optional ``maxHeight`` / ``container`` filter, plus
                ``representationId`` + ``representationVersionId`` to select an exact
                current or immutable historical generation.

        Raises:
            SubjectUnresolvedError: Nothing satisfies any entry in ``accepts``.
            SubjectArchivedError: The essence exists but is cold.
            SubjectAmbiguousError: Multiple components, no entry point, ``primary`` asked for.
            SubjectDeniedError: Not entitled to the winning representation.
            RuntimeError: The accessor has no ``http_client`` / ``asset_service_url``.

        There is deliberately NO success-shaped failure. The call either hands back
        usable bytes or raises — a node that cannot find its input must stop, not
        continue against a guess.
        """
        constraints = self._with_run_pin(asset_id, constraints)
        subject = self._resolve_once(
            asset_id,
            accepts=accepts,
            components=components,
            constraints=constraints,
            sign=False,
        )

        def _sign() -> ResolvedSubject:
            return self._resolve_once(
                asset_id,
                accepts=accepts,
                components=components,
                constraints=constraints,
                sign=True,
            )

        subject._signer = _sign
        return subject

    def _with_run_pin(
        self, asset_id: str, constraints: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """``constraints`` plus the run's ``sourcePin`` for the run's subject asset.

        Not added when the caller asks for an exact generation
        (``representationVersionId``) or passes its own pin.
        """
        pin = self.source_pin
        if not pin or not pin.get("versionId") or asset_id != self.source_pin_asset_id:
            return constraints
        given = dict(constraints or {})
        if given.get("representationVersionId") or given.get("sourcePin"):
            return constraints
        given["sourcePin"] = {
            "representationId": str(pin["representationId"]),
            "versionId": str(pin["versionId"]),
        }
        return given

    def _resolve_once(
        self,
        asset_id: str,
        *,
        accepts: list[str],
        components: str,
        constraints: dict[str, Any] | None,
        sign: bool,
    ) -> ResolvedSubject:
        """One resolve round trip, mapping every refusal onto a typed error."""
        import os

        if self._http_client is None:
            msg = (
                "AssetAccessor.resolve_subject requires an http_client; pass one via "
                "http_client= or ensure the decorator wires it in."
            )
            raise RuntimeError(msg)

        base_url = self._asset_service_url or os.environ.get("ASSET_SERVICE_URL", "")
        if not base_url:
            msg = (
                "AssetAccessor.resolve_subject requires an asset_service_url; pass one "
                "via asset_service_url= or set the ASSET_SERVICE_URL environment variable."
            )
            raise RuntimeError(msg)

        endpoint = f"{base_url.rstrip('/')}/v1/assets/{asset_id}/resolve"
        body: dict[str, Any] = {
            "accepts": list(accepts),
            "components": components,
            "sign": sign,
        }
        if constraints is not None:
            body["constraints"] = constraints

        response = self._http_client.post(endpoint, json=body)

        if response.status_code != 200:
            raise _subject_error(response, asset_id=asset_id, accepts=accepts)

        payload = response.json()
        data = payload.get("data") or {}
        derived_from = data.get("derivedFrom")
        return ResolvedSubject(
            asset_id=asset_id,
            representation_id=str(data.get("representationId") or ""),
            purpose=str(data.get("purpose") or ""),
            purpose_requested=list(data.get("purposeRequested") or accepts),
            structure=str(data.get("structure") or ""),
            primary_component_id=data.get("primaryComponentId"),
            components=[_component_from_wire(row) for row in data.get("components") or []],
            version_id=str(data["versionId"]) if data.get("versionId") else None,
            source_version_id=(
                str(data["sourceVersionId"]) if data.get("sourceVersionId") else None
            ),
            source_pin_matched=(
                bool(data["sourcePinMatched"]) if data.get("sourcePinMatched") is not None else None
            ),
            content_hash=str(data["contentHash"]) if data.get("contentHash") else None,
            derived_from=dict(derived_from) if isinstance(derived_from, dict) else None,
            _signed=sign,
        )


def _with_source_version(
    derived_from: dict[str, Any], source_pin: dict[str, Any] | None
) -> dict[str, Any]:
    """``derived_from`` plus the source version, when it names the pinned representation.

    Nodes build ``{"representationId": ...}`` themselves; the version the run was
    pinned to is added here once, so every derive node records its source version
    without being edited. A version the node set explicitly wins.
    """
    out = dict(derived_from)
    if not source_pin or out.get("versionId") is not None:
        return out
    named = out.get("representationId")
    if named and named == source_pin.get("representationId") and source_pin.get("versionId"):
        out["versionId"] = str(source_pin["versionId"])
    return out


def snake_to_camel_keys(value: Any) -> Any:
    """Top-level ``snake_case`` dict keys → ``camelCase``, values untouched.

    Applied to a stored MetaVersion ``value`` so a reader written against
    :meth:`AssetAccessor.get_metadata`'s camelCased mirror (``diarizationOutputBucket``)
    finds the same field in a pinned version (stored as ``diarization_output_bucket``).
    Keys already camelCase pass through unchanged. Deliberately shallow: nested
    payloads are producer-owned and their spelling is theirs.
    """
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(key, str) and "_" in key and not key.startswith("_"):
            head, *rest = key.split("_")
            out[head + "".join(part[:1].upper() + part[1:] for part in rest)] = item
        else:
            out[key] = item
    return out


def _optional_int(raw: Any) -> int | None:
    """``raw`` as an int, or ``None`` when absent or not a whole number."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def duration_seconds_of(detail: dict[str, Any]) -> float | None:
    """The media duration in an asset detail (``AssetAccessor.get_asset_detail``).

    The ``technical.general`` block's ``duration`` first, then the representations' own
    technical blocks: the rule :meth:`AssetAccessor.get_duration_seconds` documents, for
    a caller that already holds the detail and should not fetch it twice.
    """
    metadata = detail.get("metadata")
    # A namespace is a flat key of the metadata map (``"technical.general"``), and its
    # value is keyed by the block's field names, which are not re-cased.
    general = metadata.get("technical.general") if isinstance(metadata, dict) else None
    raw = general.get("duration") if isinstance(general, dict) else None
    if raw is None:
        return _duration_from_representations(detail.get("representations"))
    try:
        duration = float(raw)
    except (TypeError, ValueError):
        return None
    return duration if duration > 0 else None


def _positive_float(raw: Any) -> float | None:
    """``raw`` as a positive float, or ``None``. Durations arrive as strings."""
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _duration_from_technical(technical: Any) -> float | None:
    """A duration out of one representation's ``technical`` block.

    Three shapes are in the wild and all are producer-declared, so this reads
    each rather than picking one and silently missing the others:

    * flat — ``{"durationSeconds": "10"}``, written by the proxy registrar;
    * nested under ``general`` — mirrors the metadata namespace spelling;
    * on ``video`` — the shared technical shape's one video object, which
      `source-media-info` 2.0.0 writes (a ``video[]`` list from 1.0.0 is read too).

    Audio-only tracks are deliberately NOT consulted: a container whose audio
    runs longer than its video is common, and for frame extraction the video
    track's length is the one that bounds the plan.
    """
    if not isinstance(technical, dict):
        return None

    for key in ("duration_seconds", "durationSeconds"):
        found = _positive_float(technical.get(key))
        if found is not None:
            return found

    general = technical.get("general")
    if isinstance(general, dict):
        for key in ("duration_seconds", "durationSeconds"):
            found = _positive_float(general.get(key))
            if found is not None:
                return found

    video = technical.get("video")
    for track in [video] if isinstance(video, dict) else video or []:
        if not isinstance(track, dict):
            continue
        for key in ("duration_seconds", "durationSeconds"):
            found = _positive_float(track.get(key))
            if found is not None:
                return found

    return None


def _duration_from_representations(representations: Any) -> float | None:
    """The asset's duration off its representations, most authoritative first.

    ``source/original`` wins because it is the asset's own duration; a derived
    representation's is a property of that transcode. Anything else is a
    last resort, taken in the order the service returned it rather than by
    guessing a ranking among purposes this function does not know about.
    """
    if not isinstance(representations, list):
        return None

    def _purposes(rep: Any) -> list[str]:
        if not isinstance(rep, dict):
            return []
        return [str(p) for p in rep.get("purposes") or []]

    # A source rendition (``sourceRendition``) describes one store run of a live
    # source, never the asset's media; its span is the media timeline. Skipped.
    ranked = sorted(
        (
            rep
            for rep in representations
            if isinstance(rep, dict)
            and not rep.get("sourceRendition")
            and not rep.get("source_rendition")
        ),
        key=lambda rep: (
            0
            if "source/original" in _purposes(rep)
            else 1
            if any(p.startswith("proxy/") for p in _purposes(rep))
            else 2
        ),
    )
    for rep in ranked:
        found = _duration_from_technical(rep.get("technical"))
        if found is not None:
            return found
    return None


def _component_from_wire(row: dict[str, Any]) -> ResolvedComponent:
    """Build a component from the resolver's response row.

    The resolver preserves the component subtree's own key names (they are
    producer-declared), so this reads snake_case straight through rather than
    guessing at a camelCase spelling that would silently yield None.
    """
    location = row.get("location") or {}
    return ResolvedComponent(
        component_id=str(row.get("component_id") or ""),
        role=str(row.get("role") or ""),
        kind=row.get("kind"),
        format=row.get("format"),
        uri=location.get("uri"),
        signed_url=location.get("signed_url"),
        delivery=location.get("delivery"),
        storage_class=location.get("storage_class"),
        storage_status=location.get("storage_status"),
        upload_id=location.get("upload_id"),
        sequence=row.get("sequence"),
    )


#: Asset Service resolve error code -> the typed failure a node handler catches.
_RESOLVE_ERRORS = {
    "ASSET_RESOLVE_ARCHIVED": SubjectArchivedError,
    "ASSET_RESOLVE_AMBIGUOUS": SubjectAmbiguousError,
    "FORBIDDEN": SubjectDeniedError,
}


def _subject_error(response: Any, *, asset_id: str, accepts: list[str]) -> SubjectUnavailableError:
    """Map a non-200 resolve response onto a typed, actionable failure.

    Every branch raises. The previous behaviour collapsed 404, 403 and every other
    status into ``availability="pending"``, which told a caller to wait for two
    things that were never going to arrive and hid the third entirely.

    A 5xx is separated out as :class:`SubjectServiceError`, and a 401/403 as
    :class:`SubjectDeniedError`, BOTH before the error-code lookup — because the
    lookup's default is ``SubjectUnresolvedError``, which asserts something specific
    and actionable about the asset ("nothing satisfies your accepts", so produce a
    representation). For a service outage that assertion has no evidence behind it;
    for a permission failure it is actively misleading, sending an operator to look
    at the asset when the answer is an entitlement. Neither response body is
    guaranteed to carry a code, so the STATUS has to be what decides.
    """
    status = int(getattr(response, "status_code", 0) or 0)
    try:
        error = (response.json() or {}).get("error") or {}
    except Exception:  # a malformed error body must not mask the failure itself
        error = {}
    code = str(error.get("code") or "")
    detail = str(error.get("message") or f"HTTP {status or '?'}")

    if status >= 500:
        return SubjectServiceError(
            f"asset service failed resolving {asset_id!r} for accepts={accepts!r} "
            f"(HTTP {status}) — the subject's availability is unknown, not absent: {detail}",
            asset_id=asset_id,
            accepts=accepts,
        )

    if status in (401, 403):
        return SubjectDeniedError(
            f"not entitled to resolve asset {asset_id!r} for accepts={accepts!r} "
            f"(HTTP {status}): {detail}",
            asset_id=asset_id,
            accepts=accepts,
        )

    failure = _RESOLVE_ERRORS.get(code, SubjectUnresolvedError)
    return failure(
        f"could not resolve asset {asset_id!r} for accepts={accepts!r}: {detail}",
        asset_id=asset_id,
        accepts=accepts,
    )


def _is_not_found(exc: ClientError) -> bool:
    """Return ``True`` when a ``ClientError`` represents a 404-equivalent."""
    code = (exc.response or {}).get("Error", {}).get("Code", "")
    status = (exc.response or {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in {"NoSuchKey", "404", "NotFound"} or status == 404
