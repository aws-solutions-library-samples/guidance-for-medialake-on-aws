"""Main handler for the representation-register pipeline node (1.3.1).

Registers or reclassifies asset representations in two modes:

* **promote** (metadata-only): Resolves the source representation
  (purpose ``source/original``) and calls
  :meth:`~node_middleware.assets.AssetAccessor.reclassify_representation`
  to ADD a delivery purpose while keeping ``source/original``. No new bytes
  are produced; no version bump. Returns the updated purposes list.

* **derive** (new bytes): Registers the representation an upstream node
  produced, via :meth:`~node_middleware.assets.AssetAccessor.register_representation`.
  The node does NOT transcode — it is the registration step after bytes are
  already produced upstream.

Changes from 1.1.0 (derive mode)
--------------------------------
* ``outputRepresentationId`` — the producer's deterministic id is passed through
  to the catalog. 1.1.0 never sent one, so every run minted a fresh id and a
  re-run left a duplicate representation beside the first; with the id the
  catalog decides ``created`` / ``reaffirmed`` / ``superseded`` itself.
* ``derivedFromRepresentationId`` — lineage names the representation that was
  actually read (normally the presign step's ``representation_id``). 1.1.0
  hardcoded the pointer to whatever ``source/original`` resolved to at
  registration time, which is wrong for a derivative of a proxy and can name a
  newer source version than the one the bytes came from. Resolving
  ``source/original`` remains the fallback when the field is empty.
* The output reports the ``outcome`` (``created`` | ``reaffirmed`` |
  ``superseded``), ``version`` and ``superseded_from``.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from typing import Any

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    SubjectUnavailableError,
    node_handler,
)

__all__ = ["handler", "InvalidModeError"]

logger = logging.getLogger(__name__)

# Journal event names
JOURNAL_PROMOTE_COMPLETED = "REPRESENTATION_REGISTER_PROMOTE_COMPLETED"
JOURNAL_DERIVE_COMPLETED = "REPRESENTATION_REGISTER_DERIVE_COMPLETED"

# Supported modes
#: The only purpose a promote or a derived-from pointer may resolve against.
#: Spelled here rather than imported: node packages do not carry the Asset
#: Service layer. A registry rename therefore shows up as a resolve refusal
#: naming this string, not as a silent mis-resolution.
SOURCE_ORIGINAL = "source/original"

MODE_PROMOTE = "promote"
MODE_DERIVE = "derive"


class InvalidModeError(ValueError):
    """Raised when the ``mode`` config field is missing or unrecognised."""

    pass


# ``{{nodes.<instanceOrAlias>.output.<dot.path>}}`` — a reference to an upstream
# node's output field. The framework's preflight only resolves ``{{assets.*}}``;
# node-output references are resolved here against ``inputs.data`` (which carries
# the immediate upstream node's output, passed through routing nodes verbatim).
_NODE_OUTPUT_RE = re.compile(r"^\{\{\s*nodes\.[^.]+\.output\.(?P<path>[^}]+?)\s*\}\}$")


def _coerce_size_bytes(value: Any) -> int | None:
    """Coerce a resolved size reference to a non-negative int, or None.

    A ``{{nodes.*}}`` reference can land here as an int, a float (JSON numbers
    round-trip that way), or a digit string, depending on which producer measured
    it. Anything that is not a usable byte count — None, an empty string, a
    non-numeric value, or a negative — becomes None so the representation simply
    records no size. A bogus size is worse than none: it would be summed into the
    asset's storage total and silently skew it.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value >= 0 and value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = int(text)
        except ValueError:
            # An unresolved "{{...}}" literal ends up here — treat as absent.
            return None
        return parsed if parsed >= 0 else None
    return None


def _resolve_node_output_ref(value: Any, inputs: NodeInput) -> Any:
    """Resolve a ``{{nodes.*.output.<path>}}`` reference from ``inputs.data``.

    Non-string values and non-matching strings are returned unchanged. A
    matching reference whose dot-path is absent in ``inputs.data`` resolves to
    ``None`` (the caller surfaces a clear ``Missing assetId`` error).
    """
    if not isinstance(value, str):
        return value
    match = _NODE_OUTPUT_RE.match(value)
    if not match:
        return value
    return _resolve_path(inputs.data, match.group("path").strip())


def _resolve_path(data: Any, path: str) -> Any:
    """Resolve a dot path against an upstream output, returning None when absent."""
    cursor = data
    for segment in path.split("."):
        if isinstance(cursor, dict) and segment in cursor:
            cursor = cursor[segment]
        else:
            return None
    return cursor


def _prepare_embedded_metadata(
    ctx: NodeContext,
    config: dict[str, Any],
    inputs: NodeInput,
) -> tuple[str | None, dict[str, Any] | None, Any]:
    """Validate the optional embedded event contract before registration.

    Registration is durable while event publication is a separate side effect. If
    the standard, payload, or publisher is unavailable, failing before registration
    avoids creating a version whose embedded summary can never be emitted.
    """
    standard = _clean_id(config.get("embedStandard"))
    if not standard:
        return None, None, None

    payload = _resolve_node_output_ref(config.get("embeddedMetadata"), inputs)
    if payload is None:
        source_path = _clean_id(config.get("embeddedMetadataSourcePath"))
        payload = _resolve_path(inputs.data, source_path) if source_path else None
    if not isinstance(payload, dict) or not payload:
        raise ValueError(
            "embedStandard requires a non-empty embeddedMetadata object or a resolvable "
            "embeddedMetadataSourcePath; representation technical metadata is not reused "
            "implicitly"
        )

    publisher = getattr(ctx, "events", None)
    if publisher is None:
        raise ValueError(
            "embedStandard requires the events publisher (EVENT_BUS_NAME) — the embedded "
            "block write would be silently lost"
        )
    return standard, payload, publisher


def _publish_embedded_metadata(
    ctx: NodeContext,
    prepared: tuple[str | None, dict[str, Any] | None, Any],
    *,
    asset_id: str,
    result: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Publish a prevalidated standards block for the exact registered version."""
    standard, payload, publisher = prepared
    if standard is None:
        return None, None

    version = result.get("version_id")
    representation_id = result.get("representation_id")
    if not version or not representation_id:
        raise ValueError(
            "embedStandard requires representation_id and version_id from "
            "register_representation; the Asset Service response omitted one"
        )
    publisher.publish(
        "EmbeddedMetadataExtracted",
        {
            "tenant_id": ctx.tenant_id,
            "asset_id": asset_id,
            "representation_id": representation_id,
            "version_id": str(version),
            "standards": {standard: payload},
            "execution_id": ctx.execution_id,
            "node_id": ctx.node_id,
        },
    )
    return standard, str(version)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Register or reclassify a representation based on ``mode`` config.

    Flow — **promote**:
        1. Validate config (assetId, addPurposes).
        2. Resolve the source representation (purpose ``source_original``).
        3. Call ``ctx.assets.reclassify_representation(...)`` to add delivery
           purposes without touching the underlying bytes.
        4. Return updated purposes.

    Flow — **derive**:
        1. Validate config (assetId, outputPurposes, outputStructure,
           outputTechnical, outputComponents).
        2. Resolve the source representation (purpose ``source_original``)
           to obtain lineage ids.
        3. Call ``ctx.assets.register_representation(...)`` with
           ``derived_from`` pointing at the resolved representation.
        4. Return the new ``representationId``.

    Args:
        ctx: Node execution context with pipeline identity and helpers.
        inputs: Node input payload from upstream node.

    Returns:
        NodeOutput whose ``data`` dict contains:
        - ``mode``: the resolved mode string.
        - ``asset_id``: the asset that was modified.
        - ``representation_id``: the reclassified or newly created rep id.
        - ``purposes``: the final purposes list.

    Raises:
        InvalidModeError: If ``ctx.config['mode']`` is absent or unknown.
        ValueError: If required config fields are missing.
        PurposeForbidden: (promote only) If the Asset Service rejects the
            purpose change as forbidden (HTTP 422).
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config

    # --- Resolve mode ----------------------------------------------------------
    mode = config.get("mode")
    if not mode or mode not in (MODE_PROMOTE, MODE_DERIVE):
        raise InvalidModeError(
            f"Invalid or missing 'mode' in config. Got {mode!r}. "
            f"Expected one of: {MODE_PROMOTE!r}, {MODE_DERIVE!r}."
        )

    # --- Resolve assetId -------------------------------------------------------
    # The asset_id is expected to live in ctx.config["assetId"].  The preflight
    # system can resolve {{assets.<id>.resolve(...)}} references before the handler
    # runs, so the value here is already a plain string (or was provided directly
    # in the pipeline definition).
    asset_id = _resolve_node_output_ref(config.get("assetId"), inputs)
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved required config field 'assetId' "
            f"(got {config.get('assetId')!r}). Provide a literal asset id, a "
            "pre-flight {{assets.*}} reference, or a {{nodes.<id>.output.<path>}} "
            "reference resolvable from the upstream node output."
        )

    if mode == MODE_PROMOTE:
        return _handle_promote(ctx, config, asset_id, log)

    # mode == MODE_DERIVE
    return _handle_derive(ctx, config, asset_id, inputs, log)


def _handle_promote(
    ctx: NodeContext,
    config: dict[str, Any],
    asset_id: str,
    log: Any,
) -> NodeOutput:
    """Execute the promote (metadata-only) flow.

    Args:
        ctx: Node execution context.
        config: Resolved node configuration dict.
        asset_id: The asset whose representation will be reclassified.
        log: Logger instance (ctx.logger or module logger).

    Returns:
        NodeOutput with updated purposes.

    Raises:
        ValueError: If ``addPurposes`` is absent from config.
        PurposeForbidden: If the Asset Service rejects the purpose change.
    """
    add_purposes = config.get("addPurposes")
    if not add_purposes:
        raise ValueError(
            "Missing required config field 'addPurposes' for promote mode. "
            "Provide a non-empty list of purpose strings to add."
        )

    # Optional fields
    technical_override: dict[str, Any] | None = config.get("technicalOverride")
    remove_purposes: list[str] | None = config.get("removePurposes")
    status_override: str | None = config.get("statusOverride")

    log.info(
        "representation-register: starting promote",
        extra={
            "asset_id": asset_id,
            "add_purposes": add_purposes,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1. Resolve the source representation so we have its id. A promote is a
    # classification change on the ingested bytes, so ONLY the source purpose will do
    # — there is no acceptable substitute and therefore no fallback list.
    try:
        source = ctx.assets.resolve_subject(asset_id, accepts=[SOURCE_ORIGINAL])
    except SubjectUnavailableError as exc:
        # A promote with no source representation cannot be deferred into
        # correctness: there is nothing to reclassify, and reporting "pending" told
        # the caller to wait for something that was not coming.
        raise ValueError(
            f"representation-register: cannot promote asset {asset_id!r} — {exc}"
        ) from exc

    log.info(
        "representation-register: resolved source representation",
        extra={
            "asset_id": asset_id,
            "representation_id": source.representation_id,
            "purpose": source.purpose,
            "tenant_id": ctx.tenant_id,
        },
    )

    # 2. Reclassify (add delivery purposes, no bytes moved).
    result = ctx.assets.reclassify_representation(
        asset_id=asset_id,
        representation_id=source.representation_id,
        add_purposes=add_purposes,
        remove_purposes=remove_purposes,
        technical=technical_override,
        status=status_override,
    )

    log.info(
        JOURNAL_PROMOTE_COMPLETED,
        extra={
            "journal_event": JOURNAL_PROMOTE_COMPLETED,
            "asset_id": asset_id,
            "representation_id": result.get("representation_id"),
            "purposes": result.get("purposes"),
            "version_id": result.get("version_id"),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "mode": MODE_PROMOTE,
            "asset_id": result.get("asset_id", asset_id),
            "representation_id": result.get("representation_id", source.representation_id),
            "purposes": result.get("purposes", add_purposes),
            "version_id": result.get("version_id"),
            "technical_changed": result.get("technical_changed", False),
        }
    )


def _handle_derive(
    ctx: NodeContext,
    config: dict[str, Any],
    asset_id: str,
    inputs: NodeInput,
    log: Any,
) -> NodeOutput:
    """Execute the derive (new bytes) flow.

    This node does NOT transcode — it is the registration step.  The output
    URI (or component list) must already be declared in config/inputs.

    ``outputComponents`` and ``outputTechnical`` may be whole-field
    ``{{nodes.<id>.output.<path>}}`` references (e.g. the managed component list
    emitted by an upstream ``s3-copy`` node). The middleware does not resolve
    node-output references in config (only ``{{assets.*}}`` / ``{{secrets.*}}``),
    so they are resolved here against the immediate upstream output the same way
    ``assetId`` is.

    Args:
        ctx: Node execution context.
        config: Resolved node configuration dict.
        asset_id: The source asset to attach the new representation to.
        inputs: Node input payload (immediate upstream output) used to resolve
            ``{{nodes.*.output.*}}`` references in the output fields.
        log: Logger instance (ctx.logger or module logger).

    Returns:
        NodeOutput with the new representationId — or a skip marker
        (``status: "skipped_no_components"``) when the upstream produced no
        component to register, and (``status: "pending_source"``) when the
        source representation is not yet available.

    Raises:
        ValueError: If required derive config fields are absent.
        RuntimeError: Propagated from register_representation on failure.
    """
    output_purposes = config.get("outputPurposes")
    if not output_purposes:
        raise ValueError(
            "Missing required config field 'outputPurposes' for derive mode. "
            "Provide a non-empty list of purpose strings for the new representation."
        )

    output_structure = config.get("outputStructure", "single_file")
    output_technical: dict[str, Any] = (
        _resolve_node_output_ref(config.get("outputTechnical"), inputs) or {}
    )
    output_components: list[dict[str, Any]] = (
        _resolve_node_output_ref(config.get("outputComponents"), inputs) or []
    )
    # Total essence bytes. Resolved like the other derive fields, so a pipeline
    # can point it at whatever the producer measured — the encoders already
    # HeadObject their output, and s3-copy already sees each object's Size while
    # listing a prefix. Without it the representation records no size and the
    # asset's total storage is unsummable.
    output_size_bytes = _coerce_size_bytes(
        _resolve_node_output_ref(config.get("outputSizeBytes"), inputs)
    )

    # Skip — not fail, not register — when there is nothing to register. An
    # upstream producer may legitimately emit no component (e.g. audio-proxy
    # on a video-only source skips the stem), in which case its
    # ``{{nodes.*.output.*.components}}`` reference resolves to None here. A
    # representation with zero components would be junk in the catalog, and
    # failing would kill the whole pipeline over normal content.
    if not output_components:
        log.info(
            "representation-register: no components to register, skipping derive",
            extra={
                "asset_id": asset_id,
                "output_purposes": output_purposes,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "mode": MODE_DERIVE,
                "asset_id": asset_id,
                "status": "skipped_no_components",
                "representation_id": None,
            }
        )

    log.info(
        "representation-register: starting derive",
        extra={
            "asset_id": asset_id,
            "output_purposes": output_purposes,
            "output_structure": output_structure,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1. Lineage. The explicit pointer wins: it names the representation whose bytes
    # were actually read (the presign step reports it), so lineage is exact even for
    # a derivative of a proxy, or when the source has since moved to a newer version.
    # Only when the author left it empty do we resolve source/original — a derived-
    # from pointer at a proxy would otherwise record the wrong ancestry unnoticed.
    derived_from_id = _clean_id(
        _resolve_node_output_ref(config.get("derivedFromRepresentationId"), inputs)
    )
    lineage_source = "config"
    if not derived_from_id:
        try:
            source = ctx.assets.resolve_subject(asset_id, accepts=[SOURCE_ORIGINAL])
        except SubjectUnavailableError as exc:
            raise ValueError(
                f"representation-register: cannot derive from asset {asset_id!r} — {exc}"
            ) from exc
        derived_from_id = source.representation_id
        lineage_source = "source/original"

    derived_from_version = _clean_id(
        _resolve_node_output_ref(config.get("derivedFromRepresentationVersionId"), inputs)
    )
    if derived_from_version is None and lineage_source == "source/original":
        derived_from_version = getattr(source, "version_id", None)

    log.info(
        "representation-register: lineage resolved",
        extra={
            "asset_id": asset_id,
            "derived_from_representation_id": derived_from_id,
            "derived_from_representation_version_id": derived_from_version,
            "lineage_source": lineage_source,
            "tenant_id": ctx.tenant_id,
        },
    )

    # Deterministic identity, when the producer derived one. Passed through
    # untouched: the catalog owns the create / reaffirm / supersede decision.
    output_representation_id = _clean_id(
        _resolve_node_output_ref(config.get("outputRepresentationId"), inputs)
    )

    # Validate every prerequisite for the post-registration event before making
    # the registration durable. EventBridge acceptance is checked by EventPublisher.
    prepared_embedded = _prepare_embedded_metadata(ctx, config, inputs)

    derived_from: dict[str, Any] = {"representationId": derived_from_id}
    if derived_from_version is not None:
        derived_from["versionId"] = derived_from_version

    # 2. Register the new representation.
    result = ctx.assets.register_representation(
        asset_id,
        purposes=output_purposes,
        structure=output_structure,
        technical=output_technical,
        derived_from=derived_from,
        components=output_components,
        size_bytes=output_size_bytes,
        representation_id=output_representation_id,
        require_pending_tag_clear=bool(config.get("requirePendingTagClear", False)),
    )
    outcome = _outcome(result)
    embedded_standard, embedded_version = _publish_embedded_metadata(
        ctx,
        prepared_embedded,
        asset_id=asset_id,
        result=result,
    )

    log.info(
        JOURNAL_DERIVE_COMPLETED,
        extra={
            "journal_event": JOURNAL_DERIVE_COMPLETED,
            "asset_id": asset_id,
            "representation_id": result.get("representation_id"),
            "purposes": result.get("purposes"),
            "outcome": outcome,
            "version_id": result.get("version_id"),
            "superseded_from": result.get("superseded_from"),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "mode": MODE_DERIVE,
            "asset_id": result.get("asset_id", asset_id),
            "representation_id": result.get("representation_id"),
            "purposes": result.get("purposes", output_purposes),
            # What the catalog did with the identity: the fact a re-run cares about.
            "outcome": outcome,
            "version_id": result.get("version_id"),
            "superseded_from": result.get("superseded_from"),
            "derived_from_representation_id": derived_from_id,
            "derived_from_representation_version_id": derived_from_version,
            # Kept for pipelines written against 1.1.0's output shape.
            "source_representation_id": derived_from_id,
            "embedded_standard": embedded_standard,
            "embedded_version": embedded_version,
        }
    )


def _clean_id(value: Any) -> str | None:
    """A resolved id as a non-empty string, or ``None``.

    An unresolved ``{{...}}`` literal (the upstream never emitted the field) is
    absent, not an id — registering under it would poison the catalog key space.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "{{" in text:
        return None
    return text


OUTCOME_CREATED = "created"
OUTCOME_REAFFIRMED = "reaffirmed"
OUTCOME_SUPERSEDED = "superseded"


def _outcome(result: dict[str, Any]) -> str:
    """Map the catalog's answer onto one of three words.

    ``superseded_from`` set → the bytes changed under an existing identity;
    ``created`` false → same id, same bytes; otherwise a first registration.
    """
    if result.get("superseded_from") is not None:
        return OUTCOME_SUPERSEDED
    if result.get("created") is False:
        return OUTCOME_REAFFIRMED
    return OUTCOME_CREATED
