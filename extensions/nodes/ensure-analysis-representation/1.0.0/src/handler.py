"""ensure-analysis-representation (1.1.0) — reuse a speech derivative if one exists.

The speech-analysis WAV (16 kHz mono PCM, purpose ``analysis/speech``) is the most
expensive thing the native diarization producer makes: it is decoded from the
``source/original`` master, which for broadcast material is a multi-GB MXF. Every
re-run, and every OTHER speech pipeline on the same asset, used to decode it again,
because nothing asked whether it already existed.

This node asks. The derivative is identity-addressed — ``audio-normalize`` publishes
it under ``rep_identity.role_representation_id(tenant, asset, ROLE_AUDIO_ASR_DERIVATIVE)``
— so the question is not "is there something similar" but "does THIS id exist, carry
THIS purpose, declare THIS profile, and (when asked) descend from THIS source". Four
exact checks over one read of the asset tree.

* **hit** → ``status: reused``, with the representation's URI and identity, so the
  pipeline continues straight into analysis.
* **miss** → ``status: produce``, with the deterministic id the producer must publish
  under, so the produce branch and the later ``representation-register`` agree on it.

The node never produces anything and never writes. Routing is the pipeline's:
``conditional-branch`` on ``output.reused``.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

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
    node_handler,
    parse_s3_uri,
    rep_identity,
    rep_reuse,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_REUSED = "ANALYSIS_REPRESENTATION_REUSED"
JOURNAL_PRODUCE = "ANALYSIS_REPRESENTATION_PRODUCE"

STATUS_REUSED = "reused"
STATUS_PRODUCE = "produce"

DEFAULT_PURPOSE = "analysis/speech"
DEFAULT_PROFILE = "wav-16000-1ch"


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = str(config.get("assetId") or "").strip()
    if asset_id and "{{" not in asset_id:
        return asset_id
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    candidate = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
    )
    return str(candidate).strip() if candidate else ""


def _clean(value: Any) -> str:
    """A config string with unresolved ``{{...}}`` literals treated as absent."""
    text = str(value or "").strip()
    return "" if "{{" in text else text


def _first(*values: Any) -> Any:
    for value in values:
        if value not in (None, ""):
            return value
    return None


def _derived_from_id(rep: dict[str, Any]) -> str:
    pointer = rep_reuse.rep_field(rep, "derivedFrom", "derived_from")
    if not isinstance(pointer, dict):
        return ""
    return str(rep_reuse.rep_field(pointer, "representationId", "representation_id") or "")


#: The decision itself lives in the layer (``medialake_node_core.rep_reuse``) so this
#: node and ``audio-normalize``'s in-line reuse can never disagree about what counts
#: as "already there". Kept under the local name the tests were written against.
evaluate = rep_reuse.match_existing_representation
_primary_location = rep_reuse.primary_s3_location


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Decide reuse vs produce for the asset's speech-analysis derivative."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    asset_id = _resolve_asset_id(config, data)
    if not asset_id:
        raise ValueError(
            "ensure-analysis-representation: no asset id available — set 'assetId' or "
            "connect an upstream node that emits asset_id."
        )
    if ctx.assets is None:
        raise ValueError(
            "ensure-analysis-representation: ctx.assets is not configured; cannot read "
            "the asset's representations (ASSET_SERVICE_URL missing?)."
        )

    purpose = _clean(config.get("purpose")) or DEFAULT_PURPOSE
    profile = _clean(config.get("profile")) or DEFAULT_PROFILE
    source_representation_id = _clean(config.get("sourceRepresentationId"))

    # The SAME derivation audio-normalize uses for the object it publishes. If the
    # two ever disagree, a hit is impossible and the miss reason names the id.
    representation_id = rep_identity.role_representation_id(
        ctx.tenant_id, asset_id, rep_identity.ROLE_AUDIO_ASR_DERIVATIVE
    )

    reps = ctx.assets.list_representations(asset_id)
    rep, reason = evaluate(
        reps,
        representation_id=representation_id,
        purpose=purpose,
        profile=profile,
        source_representation_id=source_representation_id,
    )

    common = {
        "asset_id": asset_id,
        "representation_id": representation_id,
        "purpose": purpose,
        "profile": profile,
        "source_representation_id": source_representation_id or None,
    }

    if rep is None:
        log.info(
            JOURNAL_PRODUCE,
            extra={
                "journal_event": JOURNAL_PRODUCE,
                "reason": reason,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
                **common,
            },
        )
        return NodeOutput(
            data={"status": STATUS_PRODUCE, "reused": False, "reason": reason, **common}
        )

    uri, component, _location = _primary_location(rep)
    bucket, key = parse_s3_uri(uri)
    technical = rep.get("technical") if isinstance(rep.get("technical"), dict) else {}
    log.info(
        JOURNAL_REUSED,
        extra={
            "journal_event": JOURNAL_REUSED,
            "uri": uri,
            "version_id": _first(rep.get("currentVersionId"), rep.get("versionId")),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
            **common,
        },
    )
    return NodeOutput(
        data={
            "status": STATUS_REUSED,
            "reused": True,
            **common,
            "uri": uri,
            "bucket": bucket,
            "key": key,
            "version_id": _first(rep.get("currentVersionId"), rep.get("versionId")),
            "content_hash": _first(
                component.get("contentHash"),
                component.get("content_hash"),
                technical.get("sha256"),
            ),
            "derived_from_representation_id": _derived_from_id(rep) or None,
            "size_bytes": _first(rep.get("sizeBytes"), rep.get("size_bytes")),
            "duration_seconds": _first(
                technical.get("durationSeconds"), technical.get("duration_seconds")
            ),
        }
    )
