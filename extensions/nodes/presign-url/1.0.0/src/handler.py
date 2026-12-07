"""Presign URL node handler (1.1.2) — a fetchable link for one representation.

Turns "this asset's proxy" into a short-lived HTTPS URL that a consumer with no
Media Lake credentials can GET. Built as a standalone node because more than one
workflow needs the same thing: handing audio to an external speech-to-text
provider, handing a frame to a vision model, posting a link to a webhook, or
putting a download in an email.

Two selection modes:

* **By purpose** (the normal path) — ``POST /v1/assets/{id}/resolve`` via
  :meth:`~medialake_node_core.assets.AssetAccessor.resolve` ranks the asset's
  active representations for that purpose, authorizes the caller, and rejects
  copies that are absent or still in Glacier. All of that stays owned by the
  Asset Service; this node only reads the answer.
* **By pinned representation generation** — the same resolver call carries
  ``representationId`` + ``representationVersionId`` constraints from a compound
  trigger snapshot. The Asset Service returns that exact current or immutable
  historical generation; this node refuses a backend that ignores the pin.
* **By explicit ``sourceUri``** — signs a literal ``s3://`` object, for bytes an
  upstream node just produced that are not yet a registered representation.

Why the node signs rather than forwarding the resolver's URL: for a *managed*
origin (the Derived bucket, where the proxy nodes write) the resolver returns a
CloudFront URL bound to the caller's tenant-scoped media session cookie. An
external API cannot present that cookie, so the URL is useless to it. Signing
the resolved object URI with the pipeline role's own credentials forces the
presigned delivery plane, which is anonymously fetchable.

The URL is a bearer credential. It is returned on the node output (where the
pipeline needs it) but never written to the log or to node metadata, and the
handler logs bucket/key/expiry instead.

Changes from 1.0.0
------------------
* ``fallbackPurposes`` is honoured in the CALLER'S order. 1.0.0 re-sorted it into a
  private "most-derived first" table, so an author who listed ``source/original``
  before ``stem/audio`` — because the analysis needs the master's fidelity, not the
  smallest file — silently got the stem. The form is an ordered list; the node now
  believes it.
* The output carries the resolved representation's identity — ``version``,
  ``content_hash``, ``derived_from`` — alongside ``representation_id``, so a
  downstream ``representation-register`` can name exactly which source version its
  derivative came from, and a compound trigger's pinned snapshot has something to
  compare against.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import timedelta
from typing import Any

# Add src to path for sibling module imports.
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (tests).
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
    parse_s3_uri,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event names.
JOURNAL_URL_SIGNED = "PRESIGN_URL_SIGNED"
JOURNAL_SKIPPED = "PRESIGN_URL_SKIPPED"

_DEFAULT_EXPIRES_IN = 3600
_MIN_EXPIRES_IN = 60
_MAX_EXPIRES_IN = 43200

#: Content-Type prefix → media kind. Classifies the CONTAINER; it cannot prove a
#: video carries an audio stream (probe upstream when that must be guaranteed).
_CAPTION_TYPES = frozenset({"text/vtt", "application/x-subrip", "text/srt", "application/ttml+xml"})

#: Which media kinds each ``requireMediaKind`` setting admits.
_MEDIA_KIND_GUARDS: dict[str, frozenset[str]] = {
    "audio_or_video": frozenset({"audio", "video"}),
    "audio": frozenset({"audio"}),
    "video": frozenset({"video"}),
    "image": frozenset({"image"}),
}

#: Module-level client cache — reused across warm invocations, monkeypatched in tests.
_s3_client: Any = None


def _get_s3_client() -> Any:
    """Return a SigV4 S3 client.

    SigV4 is pinned explicitly: a presigned URL signed with the legacy S3
    signature is rejected by buckets that require SigV4 (and by any bucket in a
    region launched after 2014), and the failure only shows up at fetch time
    inside the consumer — far from this node.
    """
    global _s3_client
    if _s3_client is None:
        import boto3
        from botocore.config import Config

        _s3_client = boto3.client(
            "s3",
            config=Config(signature_version="s3v4"),
        )
    return _s3_client


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the target asset id from config, then the upstream payload."""
    asset_id = (config.get("assetId") or "").strip()
    if asset_id:
        return asset_id
    detail = data.get("detail") or {}
    if not isinstance(detail, dict):
        detail = {}
    candidate = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
    )
    return str(candidate).strip() if candidate else ""


def _clamp_expires_in(raw: Any) -> int:
    """Coerce and clamp the requested validity window into the allowed range."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_EXPIRES_IN
    return max(_MIN_EXPIRES_IN, min(_MAX_EXPIRES_IN, value))


def _accepts_chain(primary: str, fallbacks: Any) -> list[str]:
    """Build the ordered ``accepts`` list: the primary, then fallbacks AS GIVEN.

    The caller's order is the preference. 1.0.0 re-sorted fallbacks into a fixed
    "most-derived first" table on the theory that a multiselect is unordered; the
    manifest field is a ``multiselect`` whose serialised order the canvas preserves,
    and the re-sort made it impossible to prefer the master over the stem. Blanks and
    duplicates are dropped; the primary always leads and is never repeated.
    """
    chain = [primary]
    if not isinstance(fallbacks, (list, tuple)):
        return chain
    for raw in fallbacks:
        purpose = str(raw).strip()
        if purpose and purpose not in chain:
            chain.append(purpose)
    return chain


#: Essence containers that register under ``application/*`` rather than
#: ``video/*``/``audio/*``. MXF is the one that matters: it is THE broadcast news
#: interchange format, and every MXF in the news test corpus is stored as
#: ``application/mxf`` — the classifier called it ``other`` and the producer refused
#: the whole programme at resolve time.
_APPLICATION_CONTAINER_KINDS: dict[str, str] = {
    "application/mxf": "video",
    "application/x-mxf": "video",
    "application/mp4": "video",
    "application/x-mp4": "video",
    "application/mp2t": "video",
    "application/x-matroska": "video",
    "application/ogg": "audio",
}

#: Content-Types that say nothing about the bytes (an upload with no type set, an
#: object copied by a tool that did not preserve it). The key's extension is the
#: only remaining evidence and is used ONLY in that case — a real ``image/jpeg``
#: on a ``.mp4`` key is still an image.
_GENERIC_CONTENT_TYPES = frozenset(
    {"application/octet-stream", "binary/octet-stream", "application/x-www-form-urlencoded"}
)

_EXTENSION_KINDS: dict[str, str] = {
    **dict.fromkeys(
        (
            ".mxf",
            ".mp4",
            ".m4v",
            ".mov",
            ".mkv",
            ".avi",
            ".webm",
            ".wmv",
            ".mpg",
            ".mpeg",
            ".ts",
            ".mts",
            ".m2ts",
            ".mp2t",
            ".gxf",
            ".lxf",
            ".dv",
        ),
        "video",
    ),
    **dict.fromkeys(
        (".mp3", ".wav", ".flac", ".aac", ".m4a", ".aif", ".aiff", ".ogg", ".oga", ".opus", ".wma"),
        "audio",
    ),
    **dict.fromkeys(
        (".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp", ".heic", ".avif"),
        "image",
    ),
    ".vtt": "caption",
    ".srt": "caption",
    ".pdf": "document",
    ".txt": "document",
}


def _classify_media_kind(content_type: str | None, key: str | None = None) -> str:
    """Map a Content-Type (and, when it is generic, the key's extension) to a kind."""
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _GENERIC_CONTENT_TYPES:
        ct = ""
    if not ct:
        ext = ""
        if key:
            name = key.rsplit("/", 1)[-1].lower()
            ext = name[name.rfind(".") :] if "." in name else ""
        return _EXTENSION_KINDS.get(ext, "unknown" if not content_type else "other")
    if ct in _CAPTION_TYPES:
        return "caption"
    if ct in _APPLICATION_CONTAINER_KINDS:
        return _APPLICATION_CONTAINER_KINDS[ct]
    family = ct.split("/", 1)[0]
    if family in {"audio", "video", "image"}:
        return family
    if ct == "application/pdf" or family == "text":
        return "document"
    return "other"


def _normalise_derived_from(raw: Any) -> dict[str, Any] | None:
    """The stored ``derived_from`` pointer as ``{representation_id, asset_id?}``.

    The catalog stores it snake_case and the resolve route preserves that subtree,
    but a pointer written by an older producer may be camelCase. Both spellings
    are read; the output is always snake_case so ``{{nodes.x.output.derived_from
    .representation_id}}`` is one stable path.
    """
    if not isinstance(raw, dict):
        return None
    rep = raw.get("representation_id") or raw.get("representationId")
    if not rep:
        return None
    out: dict[str, Any] = {"representation_id": str(rep)}
    asset = raw.get("asset_id") or raw.get("assetId")
    if asset:
        out["asset_id"] = str(asset)
    segment = raw.get("segment_id") or raw.get("segmentId")
    if segment:
        out["segment_id"] = str(segment)
    return out


def _skip(reason: str, **extra: Any) -> NodeOutput:
    """Build a non-failing skip output (``failOnMissing`` off)."""
    return NodeOutput(
        data={"url": None, "skipped": True, "skipped_reason": reason, **extra},
        status="skipped",
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Sign a URL for one of an asset's representations.

    Flow:
        1. Resolve ``asset_id`` (config → ``inputs.data.detail.asset_id`` →
           ``inputs.data.asset_id``). Not required when ``sourceUri`` is set.
        2. Determine the object to sign: an explicit ``sourceUri``, else walk the
           purpose chain (primary, then accepted fallbacks in canonical order)
           against the Asset Service resolver and take the first hit.
        3. HEAD it so a missing/archived object fails here rather than inside the
           consumer, and enforce ``requireMediaKind`` on the Content-Type.
        4. Presign a GET and return the URL plus its expiry.

    Args:
        ctx: Node execution context (``ctx.assets``, ``ctx.time``, config).
        inputs: Upstream payload, used to fall back to an asset id.

    Returns:
        A :class:`NodeOutput` whose ``data`` carries ``url``, ``expires_in``,
        ``expires_at``, ``uri``, ``bucket``, ``key``, ``asset_id``,
        ``representation_id``, ``version``, ``content_hash``, ``derived_from``,
        ``purpose`` (the one that actually resolved), ``media_kind``,
        ``content_type`` and ``content_length``. When the target
        is unavailable and ``failOnMissing`` is off, ``status`` is ``"skipped"``
        and ``url`` is ``None``.

    Raises:
        ValueError: No asset id and no ``sourceUri``; a malformed ``sourceUri``;
            or (with ``failOnMissing`` on) no representation serving any purpose
            in the chain, a missing/archived object, or a resolved object whose
            media kind violates ``requireMediaKind``.
    """
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    source_uri = (config.get("sourceUri") or "").strip()
    requested_purpose = (config.get("purpose") or "").strip()
    expires_in = _clamp_expires_in(config.get("expiresIn", _DEFAULT_EXPIRES_IN))
    response_content_type = (config.get("responseContentType") or "").strip()
    require_media_kind = (config.get("requireMediaKind") or "any").strip() or "any"
    fail_on_missing = config.get("failOnMissing", True)
    pinned_representation_id = str(config.get("representationId") or "").strip()
    pinned_version = str(config.get("representationVersionId") or "").strip() or None
    if bool(pinned_representation_id) != (pinned_version is not None):
        raise ValueError(
            "presign-url: representationId and representationVersionId must be supplied together"
        )
    # The guard reads the Content-Type off the HEAD response, so asking for a
    # media kind implies the existence check — honour the guard over the
    # optimisation rather than silently not enforcing it.
    verify_exists = bool(config.get("verifyExists", True)) or require_media_kind != "any"

    asset_id = _resolve_asset_id(config, data)
    purpose = requested_purpose
    representation_id: str | None = None
    delivery: str | None = None
    # Identity of the resolved copy (None when signing an explicit sourceUri, which
    # is not a registered representation and has no version to pin).
    rep_version: int | None = None
    rep_content_hash: str | None = None
    rep_derived_from: dict[str, Any] | None = None

    # --- Determine the object to sign -------------------------------------
    if source_uri:
        # Explicit override: sign exactly what the caller named.
        target_uri = source_uri
        purpose = ""
    else:
        if not asset_id:
            raise ValueError(
                "presign-url: no asset id available — set 'assetId', or provide "
                "'sourceUri', or connect an upstream node that emits asset_id."
            )
        if not requested_purpose:
            raise ValueError(
                "presign-url: 'purpose' is required when 'sourceUri' is not set — "
                "it selects which representation to sign."
            )
        if ctx.assets is None:
            raise ValueError(
                "presign-url: ctx.assets is not configured; cannot resolve a "
                "representation (ASSET_SERVICE_URL missing?)."
            )

        chain = _accepts_chain(requested_purpose, config.get("fallbackPurposes"))
        log.info(
            "presign-url: resolving representation",
            extra={
                "asset_id": asset_id,
                "accepts": chain,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )

        # ONE call. The preference order travels with the request and the resolver
        # walks it, so the N-calls-until-one-sticks loop this replaces is gone —
        # along with its reason for existing, which was that every refusal used to
        # arrive as an indistinguishable "pending".
        constraints = None
        if pinned_representation_id and pinned_version is not None:
            constraints = {
                "representationId": pinned_representation_id,
                "representationVersionId": pinned_version,
            }
        resolve_kwargs = {"constraints": constraints} if constraints is not None else {}
        try:
            subject = ctx.assets.resolve_subject(asset_id, accepts=chain, **resolve_kwargs)
        except SubjectUnavailableError as exc:
            reason = str(exc)
            if not fail_on_missing:
                log.info(
                    JOURNAL_SKIPPED,
                    extra={
                        "journal_event": JOURNAL_SKIPPED,
                        "asset_id": asset_id,
                        "accepts": chain,
                        "failure": type(exc).__name__,
                        "tenant_id": ctx.tenant_id,
                    },
                )
                return _skip(
                    reason,
                    asset_id=asset_id,
                    purpose=requested_purpose,
                    representation_id=None,
                )
            raise ValueError(f"presign-url: {reason}.") from exc

        if pinned_representation_id and (
            subject.representation_id != pinned_representation_id
            or getattr(subject, "version_id", None) != pinned_version
        ):
            raise ValueError(
                "presign-url: Asset Service did not honor the requested representation "
                f"generation {pinned_representation_id}@{pinned_version}"
            )

        component = subject.primary()
        # The URI, not the delivery-plane URL: a managed origin resolves to a
        # CloudFront URL that only works with the caller's tenant media cookie and is
        # therefore useless to the external consumer this node exists to serve.
        target_uri = component.uri
        representation_id = subject.representation_id
        delivery = component.delivery
        # The purpose that ACTUALLY matched, which may be further down the chain than
        # the one asked for. Reported so a consumer can tell it got a mezzanine.
        purpose = subject.purpose
        rep_version = getattr(subject, "version_id", None)
        rep_content_hash = getattr(subject, "content_hash", None)
        rep_derived_from = _normalise_derived_from(getattr(subject, "derived_from", None))

    try:
        bucket, key = parse_s3_uri(target_uri)
    except ValueError as exc:
        raise ValueError(
            f"presign-url: cannot sign {target_uri!r} — expected an s3://bucket/key URI ({exc})."
        ) from exc

    client = _get_s3_client()

    # --- Verify the object before handing out a link ----------------------
    content_type: str | None = None
    content_length: int | None = None
    if verify_exists:
        try:
            head = client.head_object(Bucket=bucket, Key=key)
        except Exception as exc:  # ClientError and transport failures alike
            reason = f"object {target_uri!r} is not retrievable ({type(exc).__name__})"
            if not fail_on_missing:
                log.info(
                    JOURNAL_SKIPPED,
                    extra={
                        "journal_event": JOURNAL_SKIPPED,
                        "asset_id": asset_id,
                        "bucket": bucket,
                        "key": key,
                        "tenant_id": ctx.tenant_id,
                    },
                )
                return _skip(
                    reason,
                    asset_id=asset_id,
                    purpose=purpose,
                    representation_id=representation_id,
                    uri=target_uri,
                )
            raise ValueError(f"presign-url: {reason}.") from exc
        content_type = head.get("ContentType")
        raw_length = head.get("ContentLength")
        content_length = int(raw_length) if raw_length is not None else None

    media_kind = _classify_media_kind(content_type, target_uri)

    # --- Media-kind guard --------------------------------------------------
    # Catches the classic misconfiguration — a purpose that resolves to a
    # thumbnail or caption being handed to a consumer that expects essence.
    allowed_kinds = _MEDIA_KIND_GUARDS.get(require_media_kind)
    if allowed_kinds is not None and media_kind not in allowed_kinds:
        reason = (
            f"resolved object {target_uri!r} is {media_kind!r} "
            f"(Content-Type {content_type or 'unknown'!r}) but requireMediaKind="
            f"{require_media_kind!r}"
        )
        if not fail_on_missing:
            log.info(
                JOURNAL_SKIPPED,
                extra={
                    "journal_event": JOURNAL_SKIPPED,
                    "asset_id": asset_id,
                    "purpose": purpose,
                    "media_kind": media_kind,
                    "require_media_kind": require_media_kind,
                    "tenant_id": ctx.tenant_id,
                },
            )
            return _skip(
                reason,
                asset_id=asset_id,
                purpose=purpose,
                representation_id=representation_id,
                uri=target_uri,
                media_kind=media_kind,
                content_type=content_type,
            )
        raise ValueError(f"presign-url: {reason}.")

    # --- Sign -------------------------------------------------------------
    params: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if response_content_type:
        params["ResponseContentType"] = response_content_type

    url = client.generate_presigned_url(
        ClientMethod="get_object",
        Params=params,
        ExpiresIn=expires_in,
    )

    now = ctx.time.now_utc() if ctx.time is not None else None
    expires_at = (now + timedelta(seconds=expires_in)).isoformat() if now else None

    # The URL itself is a bearer credential — bucket/key/expiry are logged, the
    # signed URL is not.
    log.info(
        JOURNAL_URL_SIGNED,
        extra={
            "journal_event": JOURNAL_URL_SIGNED,
            "asset_id": asset_id,
            "representation_id": representation_id,
            "purpose": purpose if not source_uri else None,
            "bucket": bucket,
            "key": key,
            "expires_in": expires_in,
            "expires_at": expires_at,
            "verified": bool(verify_exists),
            "media_kind": media_kind,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "url": url,
            "expires_in": expires_in,
            "expires_at": expires_at,
            "uri": target_uri,
            "bucket": bucket,
            "key": key,
            "asset_id": asset_id,
            "representation_id": representation_id,
            # Identity of what was signed, so a downstream register can say
            # "derived from THIS version" and a pinned snapshot can be compared.
            "version_id": rep_version,
            "content_hash": rep_content_hash,
            "derived_from": rep_derived_from,
            # The purpose that actually resolved — may be a fallback, so a
            # downstream step (or an operator) can see which copy was signed.
            "purpose": purpose or None,
            "requested_purpose": requested_purpose or None,
            "source": "sourceUri" if source_uri else "resolver",
            "resolver_delivery": delivery,
            "media_kind": media_kind,
            "content_type": response_content_type or content_type,
            "content_length": content_length,
            "skipped": False,
        }
    )
