"""Curated presentation art — validation, key derivation, storage, supersede.

Presentation art is a curated image chosen by a human (or, later, proposed by a
pipeline) to represent something in the UI: an entity's key art, a collection's
cover. It is **not a catalog asset**. It is never registered as an
Asset / Representation / Location, so the asset indexer never sees it and it can
never appear in asset search, collection membership or an asset count. That
exclusion is structural — there is no filter anywhere to keep in sync.

This module is the one implementation of the write path, shared by every owning
domain. It lives in the shared-utilities layer rather than in a domain layer on
purpose: per-domain layers package each domain's ``domain``/``infra`` as bare
top-level packages, so a route in the entities service cannot import one in
collections. Anything both need must live here or be duplicated — and the
security-relevant half of this module (content sniffing, format rejection,
metadata stripping) is the last thing that should exist in two drifting copies.

Where the bytes go::

    s3://{display_bucket}/tenant/{tenantId}/{ownerType}/{ownerId}/{slot}/{hash}.{ext}

Keys are **content-addressed**: the hash of the stored bytes is the filename. So
replacing a piece of art writes a new key, which CloudFront serves immediately
with no invalidation, and the previous object stays addressable for the supersede
retention window. Nothing is ever overwritten in place.

Three things a caller must understand:

1. **The caller supplies final bytes.** Cropping and re-encoding happen in the
   browser, so what arrives is exactly what will be displayed. This module does
   not decode, resize or re-encode — it validates and stores. That is what makes
   the content hash meaningful and keeps an imaging dependency out of the API
   Lambdas.
2. **Writes need a tenant-tagged principal.** The Display bucket denies untagged
   writes, which is what confines each service to its own tenant prefix. A
   caller whose role carries no ``TenantId`` session tag gets ``AccessDenied``
   from S3, not a validation error.
3. **Superseding is a tag, not a delete.** :func:`mark_superseded` flags the old
   object and a tag-filtered lifecycle rule reclaims it after 30 days. Until then
   it is recoverable, which is what makes an accidental replacement (or a bad
   entity merge) undoable.

"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Final

import boto3
from botocore.exceptions import ClientError

from shared_utilities.exceptions import ValidationError

# ---------------------------------------------------------------------------
# Contract shared with infra (DUPLICATED — see the warning below)
# ---------------------------------------------------------------------------
#
# These four values also exist in ``infra/constants/_infrastructure.py`` as
# ``S3.DisplayArt``, because a Lambda layer cannot import the synth-time infra
# package. A mismatch would be SILENT in the worst way: this module would tag
# objects the bucket's lifecycle rule does not match, and superseded art would
# accumulate forever while looking cleaned up.
# ``backend/tests/guardrails/test_display_art_tag_contract.py`` fails the build
# if the two copies drift. Change both, or neither.

#: Object tag marking art that has been replaced and may be reclaimed.
SUPERSEDED_TAG_KEY: Final = "medialake-superseded"
SUPERSEDED_TAG_VALUE: Final = "true"

#: Days a superseded object is retained before the lifecycle rule expires it.
#: Informational here — the bucket, not this module, enforces it.
SUPERSEDED_EXPIRATION_DAYS: Final = 30

#: Slots an owner may hold art in, one object per (owner, slot).
SLOT_POSTER: Final = "poster"
SLOT_BANNER: Final = "banner"
SLOT_SQUARE: Final = "square"
SLOTS: Final = (SLOT_POSTER, SLOT_BANNER, SLOT_SQUARE)

#: Aspect ratio each slot is cropped to, as ``(width, height)``.
SLOT_ASPECTS: Final = {
    SLOT_POSTER: (2, 3),
    SLOT_BANNER: (16, 9),
    SLOT_SQUARE: (1, 1),
}

# ---------------------------------------------------------------------------
# Ingest policy
# ---------------------------------------------------------------------------

#: Accepted stored formats, mapped to the extension used in the key.
#:
#: WebP is what the browser bake produces; the others are accepted because a
#: client that cannot encode WebP falls back, and because an automated producer
#: (a pipeline fetching a portrait) may hand us what it found.
#:
#: SVG is **absent deliberately**. It is a document, not a bitmap: it can carry
#: ``<script>``, and served from the app's own origin a direct navigation to it
#: would run that script same-origin. The CloudFront response-headers policy on
#: ``/media/display/*`` sandboxes the navigation case as a second line of
#: defence, but the first line is never storing one.
#:
#: GIF is absent for a duller reason: an animated poster is a product decision
#: nobody has made, and accepting the format quietly makes it.
ALLOWED_FORMATS: Final = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/avif": "avif",
}

#: Maximum stored size. The browser clamps the long edge to 2048px and encodes
#: WebP at q82, which lands well under this; the cap is here to bound what a
#: direct API caller can store, not to shape the normal path.
MAX_BYTES: Final = 2 * 1024 * 1024

#: Below this, a card renders visibly soft. Rejected rather than warned: art is
#: chosen once and looked at for a long time.
MIN_DIMENSION: Final = 200

#: Above this, something is wrong with the caller — the bake clamps to 2048.
MAX_DIMENSION: Final = 4096

#: Magic-byte signatures, checked against the actual bytes. The declared
#: content type is a claim; this is the evidence.
#:
#: The uploads service trusts the declared MIME because its presigned-PUT
#: signature is computed over it and substituting one would invalidate the
#: signature. Here we hold the bytes, so there is no reason to trust anything.
_SNIFFERS: Final = (
    ("image/jpeg", lambda b: b[:3] == b"\xff\xd8\xff"),
    ("image/png", lambda b: b[:8] == b"\x89PNG\r\n\x1a\n"),
    ("image/webp", lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP"),
    # AVIF is ISO-BMFF: 4-byte size, 'ftyp', then a brand. Accept the brands
    # that mean "single still image" and not the sequence/heic variants.
    ("image/avif", lambda b: b[4:8] == b"ftyp" and b[8:12] in (b"avif", b"avis")),
)

#: Markers for embedded metadata blocks we refuse to store.
#:
#: The browser bake re-encodes through a canvas, which drops metadata by
#: construction — so a payload that still carries EXIF did not come from our
#: cropper. That is worth failing on rather than shrugging at: a phone photo's
#: EXIF carries GPS coordinates, and presentation art is served to every member
#: of the tenant. The client is not a trust boundary.
_METADATA_MARKERS: Final = (
    b"Exif\x00\x00",
    b"http://ns.adobe.com/xap/1.0/",  # XMP packet header
)

#: An animated WebP carries an ANIM chunk in its RIFF container.
_WEBP_ANIM_CHUNK: Final = b"ANIM"

_HASH_LENGTH: Final = 32

#: Every display key begins here. Used to tell a key from a path (and from an
#: absolute URL) without guessing.
_TENANT_ROOT: Final = "tenant"
_SAFE_SEGMENT: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class StoredArt:
    """The result of storing a piece of presentation art.

    Attributes:
        key: The S3 object key, content-addressed.
        media_path: The unsigned ``/media/display/...`` path the UI renders. This
            is what belongs in the owner's field — not the key, not a signed URL,
            and not an asset id.
        content_hash: Full hex sha256 of the stored bytes (the key carries a
            truncation of it).
        content_type: The SNIFFED type, which is what was stored as the object's
            ``Content-Type``. May differ from what the caller declared.
        size_bytes: Stored size.
        width: Pixel width read from the image header.
        height: Pixel height read from the image header.
    """

    key: str
    media_path: str
    content_hash: str
    content_type: str
    size_bytes: int
    width: int
    height: int


# ---------------------------------------------------------------------------
# Lazy client (module import must stay side-effect free — guardrail P3)
# ---------------------------------------------------------------------------

_s3_client: Any = None


def _get_s3_client() -> Any:
    """Return the module-level S3 client, creating it on first use."""
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


# ---------------------------------------------------------------------------
# Key derivation
# ---------------------------------------------------------------------------


def display_key(
    tenant_id: str,
    owner_type: str,
    owner_id: str,
    slot: str,
    content_hash: str,
    ext: str,
) -> str:
    """Build the content-addressed key for a piece of presentation art.

    Mirrors ``S3.KeyLayouts.display_key`` in the infra constants package (which
    this layer cannot import). The guardrail test asserts the two agree.

    ``slot`` is a key segment rather than part of the filename so one owner can
    hold a poster and a banner side by side without either overwriting the other.
    """
    return f"tenant/{tenant_id}/{owner_type}/{owner_id}/{slot}/{content_hash}.{ext.lstrip('.')}"


def media_path(key: str) -> str:
    """The unsigned CloudFront path for a display key.

    Authorization comes from the tenant media cookie, whose policy wildcards the
    kind segment (``/media/*/tenant/{tenantId}/*``) — which is why display art
    needed no new signing scope.
    """
    return f"/media/display/{key.lstrip('/')}"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_slot(slot: str) -> str:
    """Return ``slot`` if it is a known slot, else raise ``ValidationError``."""
    if slot not in SLOTS:
        raise ValidationError(
            f"unknown art slot {slot!r} — expected one of {', '.join(SLOTS)}",
            field="slot",
        )
    return slot


def _validate_path_segment(value: str, field: str) -> str:
    """Reject anything that could escape or forge a key segment.

    Owner ids reach us from a path parameter. A value containing ``/`` or ``..``
    would write outside the intended prefix — and because the bucket policy scopes
    writes to ``tenant/{tenantId}/*``, traversal above the tenant root fails
    closed at S3. Inside the tenant it would not, so this is the gate that keeps
    one owner's art out of another's prefix.
    """
    if not value or not _SAFE_SEGMENT.match(value):
        raise ValidationError(
            f"{field} must be alphanumeric with dots, dashes or underscores", field=field
        )
    return value


def sniff_content_type(data: bytes) -> str:
    """Return the content type implied by the bytes themselves.

    Raises:
        ValidationError: if the bytes match no accepted format. The message names
            what we accept rather than what we think was sent, because the point
            of sniffing is that the sender's claim is not evidence.
    """
    for content_type, matches in _SNIFFERS:
        if matches(data):
            return content_type
    raise ValidationError(
        "unsupported image format — accepted formats are "
        f"{', '.join(sorted(ALLOWED_FORMATS))} (SVG is not accepted)",
        field="bytes",
    )


def read_dimensions(data: bytes, content_type: str) -> tuple[int, int]:
    """Read pixel dimensions from an image header without decoding the image.

    Header parsing only — no pixel decode, no imaging dependency in the Lambda.
    Enough to enforce the dimension policy and to record what was stored.

    Raises:
        ValidationError: if the header is truncated or malformed. A file whose
            dimensions cannot be read is not a file we are willing to serve.
    """
    try:
        if content_type == "image/png":
            # IHDR is the first chunk: 8-byte signature, 4-byte length,
            # 4-byte type, then width/height as big-endian uint32.
            return (
                int.from_bytes(data[16:20], "big"),
                int.from_bytes(data[20:24], "big"),
            )
        if content_type == "image/jpeg":
            return _jpeg_dimensions(data)
        if content_type == "image/webp":
            return _webp_dimensions(data)
        if content_type == "image/avif":
            return _avif_dimensions(data)
    except (IndexError, ValueError) as exc:  # pragma: no cover - defensive
        raise ValidationError(f"could not read image dimensions: {exc}", field="bytes") from exc
    raise ValidationError(f"cannot read dimensions for {content_type}", field="bytes")


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """Walk JPEG segments to the first SOF marker and read its frame size."""
    i = 2  # skip SOI
    end = len(data)
    while i + 9 < end:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        # SOF0..SOF3, SOF5..SOF7, SOF9..SOF11, SOF13..SOF15 carry the frame
        # header; DHT/JPG/DAC (0xC4, 0xC8, 0xCC) sit in the same range and do not.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[i + 5 : i + 7], "big")
            width = int.from_bytes(data[i + 7 : i + 9], "big")
            return width, height
        segment_length = int.from_bytes(data[i + 2 : i + 4], "big")
        if segment_length <= 0:
            break
        i += 2 + segment_length
    raise ValidationError("JPEG has no frame header", field="bytes")


def _webp_dimensions(data: bytes) -> tuple[int, int]:
    """Read dimensions from a VP8/VP8L/VP8X WebP chunk."""
    chunk = data[12:16]
    if chunk == b"VP8X":
        # Canvas size is 24-bit little-endian, stored minus one.
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    if chunk == b"VP8 ":
        return (
            int.from_bytes(data[26:28], "little") & 0x3FFF,
            int.from_bytes(data[28:30], "little") & 0x3FFF,
        )
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    raise ValidationError("unrecognised WebP chunk", field="bytes")


def _avif_dimensions(data: bytes) -> tuple[int, int]:
    """Read dimensions from an AVIF ``ispe`` box.

    ``ispe`` (image spatial extents) is the authoritative size and appears in the
    metadata boxes ahead of the image data, so a scan for it is bounded in
    practice. Searching rather than walking the box tree keeps this short at the
    cost of being approximate — acceptable because the value is used only to
    enforce the dimension policy, never to decode.
    """
    marker = data.find(b"ispe")
    if marker == -1:
        raise ValidationError("AVIF has no ispe box", field="bytes")
    base = marker + 8  # skip 'ispe' + version/flags
    return (
        int.from_bytes(data[base : base + 4], "big"),
        int.from_bytes(data[base + 4 : base + 8], "big"),
    )


def _reject_embedded_metadata(data: bytes, content_type: str) -> None:
    """Refuse bytes carrying EXIF/XMP, or an animated WebP."""
    for marker in _METADATA_MARKERS:
        if marker in data:
            raise ValidationError(
                "image carries embedded metadata (EXIF/XMP) — presentation art must be "
                "re-encoded before upload so location and camera data cannot leak",
                field="bytes",
            )
    if content_type == "image/webp" and _WEBP_ANIM_CHUNK in data[:1024]:
        raise ValidationError("animated images are not accepted as presentation art", field="bytes")


def validate_art_bytes(data: bytes) -> tuple[str, int, int]:
    """Run the full ingest policy over candidate bytes.

    Order matters: size first (cheapest, and bounds the work everything else
    does), then format from the bytes, then metadata, then dimensions.

    Returns:
        ``(sniffed_content_type, width, height)``.

    Raises:
        ValidationError: on any policy failure, with ``field`` set so the API can
            surface which part of the request was wrong.
    """
    if not data:
        raise ValidationError("no image bytes supplied", field="bytes")
    if len(data) > MAX_BYTES:
        raise ValidationError(
            f"image is {len(data)} bytes, over the {MAX_BYTES}-byte limit for presentation art",
            field="bytes",
        )

    content_type = sniff_content_type(data)
    _reject_embedded_metadata(data, content_type)

    width, height = read_dimensions(data, content_type)
    if width < MIN_DIMENSION or height < MIN_DIMENSION:
        raise ValidationError(
            f"image is {width}x{height}; presentation art must be at least "
            f"{MIN_DIMENSION}px on both edges",
            field="bytes",
        )
    if width > MAX_DIMENSION or height > MAX_DIMENSION:
        raise ValidationError(
            f"image is {width}x{height}; presentation art must be at most "
            f"{MAX_DIMENSION}px on both edges",
            field="bytes",
        )
    return content_type, width, height


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def store_art(
    *,
    bucket: str,
    tenant_id: str,
    owner_type: str,
    owner_id: str,
    slot: str,
    data: bytes,
) -> StoredArt:
    """Validate and store presentation art, returning where it landed.

    Idempotent by construction: the key is derived from the content, so storing
    the same bytes for the same owner and slot twice writes the same object twice
    and the second write is a no-op in effect. That is what makes a retried
    request safe.

    The object's ``Content-Type`` is set from the SNIFFED type, never from a
    caller's claim — paired with ``X-Content-Type-Options: nosniff`` at the edge,
    that fixes how a browser will interpret the body.

    Raises:
        ValidationError: if the bytes or the identifiers fail policy.
        ClientError: if S3 refuses the write. An ``AccessDenied`` here usually
            means the caller's role carries no ``TenantId`` session tag, which the
            bucket policy requires.
    """
    validate_slot(slot)
    _validate_path_segment(tenant_id, "tenantId")
    _validate_path_segment(owner_type, "ownerType")
    _validate_path_segment(owner_id, "ownerId")

    content_type, width, height = validate_art_bytes(data)
    full_hash = hashlib.sha256(data).hexdigest()
    key = display_key(
        tenant_id,
        owner_type,
        owner_id,
        slot,
        full_hash[:_HASH_LENGTH],
        ALLOWED_FORMATS[content_type],
    )

    _get_s3_client().put_object(
        Bucket=bucket,
        Key=key,
        Body=data,
        ContentType=content_type,
        # Long-lived: the key changes when the content does, so the object at a
        # given key is immutable and safe to cache indefinitely.
        CacheControl="public, max-age=31536000, immutable",
    )

    return StoredArt(
        key=key,
        media_path=media_path(key),
        content_hash=full_hash,
        content_type=content_type,
        size_bytes=len(data),
        width=width,
        height=height,
    )


def copy_art_to_owner(
    *,
    bucket: str,
    source_key: str,
    tenant_id: str,
    owner_type: str,
    owner_id: str,
    slot: str,
    content_hash: str,
    content_type: str,
) -> StoredArt | None:
    """Server-side copy an existing object to a NEW owner's prefix.

    Used when an entity merge moves the surviving identity's art: the winner must
    end up with the object under **its own** prefix, not a reference into the
    loser's. That is not tidiness — erasing the loser later deletes everything
    under ``tenant/{t}/entity/{loser}/``, which would silently take the survivor's
    poster with it.

    No bytes are read. The content hash comes from the caller's provenance row, so
    the destination key is derived without downloading, and because the key is
    content-addressed the copy lands at exactly the key a fresh upload of the same
    image would produce — which keeps "same art, same object" true across a merge.

    ``width``/``height``/``size_bytes`` on the returned value are zero: this
    function does not inspect the image, and the caller already holds the real
    values on the row it is copying from.

    Returns ``None`` if the copy cannot be made — a missing source (already
    reclaimed, say), an unknown content type, or an identifier that would not form
    a well-formed key. Failing closed rather than raising keeps the contract the
    merge path relies on: it may leave the winner's art alone, but it must never
    point it at something that does not exist or write outside the display layout.
    Every input here comes off a stored provenance row rather than a request, but
    ``store_art`` validates the same identifiers and a key-building primitive that
    validates on one path and not the other is the kind of asymmetry that stops
    being theoretical the moment a new caller appears.
    """
    ext = ALLOWED_FORMATS.get(content_type)
    if not ext or not source_key:
        return None
    if slot not in SLOTS or not _is_display_key(source_key):
        return None
    for value in (tenant_id, owner_type, owner_id):
        if not value or not _SAFE_SEGMENT.match(value):
            return None
    if not content_hash:
        return None
    destination = display_key(
        tenant_id, owner_type, owner_id, slot, content_hash[:_HASH_LENGTH], ext
    )
    if destination == source_key:
        return None
    try:
        _get_s3_client().copy_object(
            Bucket=bucket,
            Key=destination,
            CopySource={"Bucket": bucket, "Key": source_key},
            ContentType=content_type,
            CacheControl="public, max-age=31536000, immutable",
            MetadataDirective="REPLACE",
            # REPLACE rather than COPY so a superseded-tag on the SOURCE is not
            # inherited: the destination is becoming the live object, and copying
            # the tag would schedule it for deletion.
            TaggingDirective="REPLACE",
            Tagging="",
        )
    except ClientError:
        return None
    return StoredArt(
        key=destination,
        media_path=media_path(destination),
        content_hash=content_hash,
        content_type=content_type,
        size_bytes=0,
        width=0,
        height=0,
    )


def mark_superseded(*, bucket: str, key: str) -> bool:
    """Tag an object as superseded so the lifecycle rule can reclaim it.

    This is the whole cleanup mechanism. A content-addressed key carries no age
    or generation information and cannot say whether it is still referenced, so
    an unconditional expiry rule would delete art that is currently on screen.
    Tagging is the moment the clock starts, and it is the owning service — the
    only thing that knows the reference is gone — that starts it.

    Deliberately best-effort. Failing a user's "change the poster" request
    because a bookkeeping tag did not stick would be the wrong trade: the cost of
    a missed tag is one object that lingers, and the periodic reconciliation the
    owning domain performs on delete will catch it.

    Args:
        bucket: The Display bucket.
        key: The object to reclaim, as either a raw display key or a
            ``/media/display/...`` path — callers hold both forms (a provenance
            row stores the key, an owner's rendered field stores the path).

    Returns:
        ``True`` if the object is now tagged, ``False`` if it was already gone or
        the tag could not be written.
    """
    key = _object_key(key)
    if not key:
        return False
    try:
        _get_s3_client().put_object_tagging(
            Bucket=bucket,
            Key=key,
            Tagging={"TagSet": [{"Key": SUPERSEDED_TAG_KEY, "Value": SUPERSEDED_TAG_VALUE}]},
        )
    except ClientError:
        return False
    return True


def clear_superseded(*, bucket: str, key: str) -> bool:
    """Un-tag an object, so a re-selected image is not reclaimed underneath us.

    Reachable because keys are content-addressed: choose art A, replace it with
    B (A is now tagged), then change your mind inside the retention window. The
    key for A still exists and is still tagged for deletion, so a write that
    "succeeds" would leave the poster pointing at an object scheduled to vanish.

    Best-effort, like :func:`mark_superseded`, and for the same reason. Accepts a
    raw key or a ``/media/display/...`` path.
    """
    key = _object_key(key)
    if not key:
        return False
    try:
        _get_s3_client().delete_object_tagging(Bucket=bucket, Key=key)
    except ClientError:
        return False
    return True


def strip_media_prefix(value: str) -> str:
    """Reduce a stored ``/media/display/{key}`` path back to its S3 key.

    Returns ``""`` for anything that is not a display path — including an external
    URL or a ``/media/thumb/*`` path left over from the pre-display-art
    asset-thumbnail model — so a caller cannot be tricked into addressing an object
    in another plane.
    """
    if not value:
        return ""
    prefix = "/media/display/"
    if not value.startswith(prefix):
        return ""
    return value[len(prefix) :]


def _object_key(value: str) -> str:
    """Accept either a display key or a ``/media/display/`` path, return the key.

    Callers legitimately hold BOTH forms: an owner's rendered field stores the
    media path, while a provenance row stores the raw object key. Requiring one or
    the other made every supersede call from a row a silent no-op — the tag was
    never written, ``mark_superseded`` reported ``False`` into a best-effort call
    site that ignored it, and superseded objects accumulated forever while the
    lifecycle rule looked correctly configured.

    Still refuses anything that is not plainly a display object:

    * a ``/media/`` path of another kind (``thumb``, ``proxy``, ``tiles``) — those
      are the asset plane and nothing here may tag them;
    * an absolute URL, so a stored external value cannot steer an S3 call;
    * a key outside the tenant root, which no display object has. Enforced on BOTH
      forms: ``/media/display/../x`` strips to ``../x``, which is not under
      ``tenant/``, so checking only the raw-key branch would let a traversal
      through in path form. The bucket policy denies the resulting write anyway,
      but a function whose job is to refuse unaddressable values should not be
      relying on that.
    """
    if not value:
        return ""
    if value.startswith("/media/"):
        key = strip_media_prefix(value)
    elif value.startswith(f"{_TENANT_ROOT}/"):
        key = value
    else:
        return ""
    return key if _is_display_key(key) else ""


def _is_display_key(key: str) -> bool:
    """Whether ``key`` is a well-formed display object key.

    Requires the tenant root and rejects any traversal or empty segment, so a
    normalised value can never address an object outside the display layout.
    """
    if not key.startswith(f"{_TENANT_ROOT}/"):
        return False
    segments = key.split("/")
    return all(segment and segment != ".." and segment != "." for segment in segments)
