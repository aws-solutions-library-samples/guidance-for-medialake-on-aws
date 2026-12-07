"""Configuration for upload Lambda handlers.

This module provides configuration constants and environment variable access
for the upload system.
"""

import os

# S3 Configuration
S3_BUCKET = os.environ["S3_BUCKET"]
S3_REGION = os.environ.get("AWS_REGION", "us-east-1")

# Upload settings
MULTIPART_THRESHOLD = 100 * 1024 * 1024  # 100 MiB
CHUNK_SIZE = 100 * 1024 * 1024  # 100 MiB
PRESIGNED_URL_EXPIRY = 14400  # 4 hours (for multipart parts)
PRESIGNED_URL_EXPIRY_SINGLE = 3600  # 1 hour (for single-part)

# File limits
# Ceiling for the *upload* path only. The S3 connector ingest path has no such cap,
# so a lower value here made the UI arbitrarily stricter than the connector for the
# same file. Set to S3's own single-object limit (5 TiB) so the upload path is bounded
# by the storage service rather than by application policy.
# Note this is only a declared-size check at presign time; ``complete_upload`` in
# ``api/handler.py`` still compares the *actual* object size against the declared size and rejects (and deletes)
# an object that came in larger than declared. That check is the real security control.
# Upload-portal aliases may still impose a smaller per-portal maxSize.
MAX_ASSET_SIZE = 5 * 1024 * 1024 * 1024 * 1024  # 5 TiB (S3 max object size)
MAX_FILE_NAME_LENGTH = 255

# Allowed types (prefixes for wildcard matching)
ASSET_ALLOWED_TYPE_PREFIXES = ["image/", "audio/", "video/"]

# Content types that carry no information, so the filename extension is consulted
# instead. Browsers report an empty type for professional media formats (EXR, DPX,
# HDR, TGA, camera RAW, ...), and some API clients send octet-stream for everything.
GENERIC_CONTENT_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream"})

# Extension -> MIME for formats a browser cannot type itself. Mirrors the S3
# connector's EXTENSION_MAP (extensions/connectors/s3/*/src/classifier.py) and the
# frontend's mime-types.ts, so the same file classifies identically whether it is
# uploaded through the UI or discovered in a bucket.
EXTENSION_CONTENT_TYPES = {
    # HDR / scene-linear
    "exr": "image/x-exr",
    "sxr": "image/x-exr",
    "hdr": "image/vnd.radiance",
    "rgbe": "image/vnd.radiance",
    "dpx": "image/x-dpx",
    # JPEG 2000 family
    "jp2": "image/jp2",
    "j2k": "image/jp2",
    "j2c": "image/jp2",
    "jpf": "image/jpx",
    "jpx": "image/jpx",
    # Modern delivery
    "jxl": "image/jxl",
    "avif": "image/avif",
    "avifs": "image/avif-sequence",
    "heic": "image/heic",
    "heif": "image/heif",
    # Legacy / interchange raster
    "tga": "image/x-tga",
    "dib": "image/bmp",
    "pcx": "image/x-pcx",
    "dds": "image/vnd-ms.dds",
    "sgi": "image/sgi",
    "ico": "image/x-icon",
    "qoi": "image/qoi",
    "ras": "image/x-cmu-raster",
    "xbm": "image/x-xbitmap",
    "xpm": "image/x-xpixmap",
    "jfif": "image/jpeg",
    "jpe": "image/jpeg",
    "apng": "image/apng",
    # Self-contained raster images; the proxy node renders the flattened composite
    # Photoshop embeds. PSB is the large-document variant (psd-tools decodes both).
    "psd": "image/vnd.adobe.photoshop",
    "psb": "image/vnd.adobe.photoshop",
    # Netpbm
    "pbm": "image/x-portable-bitmap",
    "pgm": "image/x-portable-graymap",
    "ppm": "image/x-portable-pixmap",
    "pnm": "image/x-portable-anymap",
    "pfm": "image/x-portable-floatmap",
    # Camera RAW
    "3fr": "image/x-hasselblad-3fr",
    "arw": "image/x-sony-arw",
    "arq": "image/x-sony-arq",
    "bay": "image/x-casio-bay",
    "cap": "image/x-phaseone-cap",
    "cr2": "image/x-canon-cr2",
    "cr3": "image/x-canon-cr3",
    "crw": "image/x-canon-crw",
    "cs1": "image/x-captureshop-cs1",
    "dcr": "image/x-kodak-dcr",
    "dcs": "image/x-kodak-dcs",
    "dng": "image/x-adobe-dng",
    "drf": "image/x-kodak-drf",
    "eip": "image/x-phaseone-eip",
    "erf": "image/x-epson-erf",
    "fff": "image/x-hasselblad-fff",
    "gpr": "image/x-gopro-gpr",
    "iiq": "image/x-phaseone-iiq",
    "k25": "image/x-kodak-k25",
    "kc2": "image/x-kodak-kc2",
    "kdc": "image/x-kodak-kdc",
    "mdc": "image/x-minolta-mdc",
    "mef": "image/x-mamiya-mef",
    "mos": "image/x-leaf-mos",
    "mrw": "image/x-minolta-mrw",
    "nef": "image/x-nikon-nef",
    "nrw": "image/x-nikon-nrw",
    "orf": "image/x-olympus-orf",
    "pef": "image/x-pentax-pef",
    "pxn": "image/x-logitech-pxn",
    "qtk": "image/x-apple-qtk",
    "raf": "image/x-fuji-raf",
    "rdc": "image/x-dfm-rdc",
    "rw2": "image/x-panasonic-rw2",
    "rwl": "image/x-leica-rwl",
    "rwz": "image/x-rawzor-rwz",
    "sr2": "image/x-sony-sr2",
    "srf": "image/x-sony-srf",
    "srw": "image/x-samsung-srw",
    "sti": "image/x-sinar-sti",
    "x3f": "image/x-sigma-x3f",
}

# DynamoDB tables
ASSET_UPLOADS_TABLE = os.environ["ASSET_UPLOADS_TABLE"]
# Uploads-owned table for aliases + reverse-indexed upload grants (introduced in
# the aliases/grants slice; provisioned in the infra slice). Optional at import so
# the existing single-upload flow does not require it to be set.
UPLOAD_ALIASES_TABLE = os.environ.get("UPLOAD_ALIASES_TABLE", "")

# TTL for upload sessions (24 hours)
UPLOAD_SESSION_TTL = 86400

# Scratch (ephemeral) upload context.
#
# Scratch uploads (e.g. an agent drag-and-drop) are read/analyzed by a consumer
# and then reaped — they never become library assets. The key prefix and TTL are
# configurable with sensible defaults; the TTL drives BOTH the DynamoDB session
# TTL and the S3 lifecycle expiry for the scratch prefix, so a value set here and
# the bucket lifecycle rule stay aligned.
SCRATCH_KEY_PREFIX = os.environ.get("SCRATCH_KEY_PREFIX", "scratch")

# Two roots for media saved out of a generative workflow, both TENANT-prefixed.
#
# Split by ownership rather than by producer: the same generated clip may be
# meant for the whole tenant or kept by one person, and that is a choice made at
# save time, not a property of how it was made. Keeping them as separate roots
# means a bucket policy or lifecycle rule can address one without the other.
SHARED_MEDIA_KEY_PREFIX = os.environ.get("SHARED_MEDIA_KEY_PREFIX", "shared")
USER_MEDIA_KEY_PREFIX = os.environ.get("USER_MEDIA_KEY_PREFIX", "user")
SCRATCH_TTL = int(os.environ.get("SCRATCH_TTL", str(24 * 60 * 60)))  # 24h default

# Registration-core handoff (asset context).
#
# On completing an ``asset`` upload, Uploads is an intake adapter over the shared
# registration core: it calls ``POST /assets`` (source=upload) via a SigV4-signed
# execute-api request, which the custom authorizer's IAM strategy resolves from the
# ``X-Source-Service`` header. The API base comes from the consolidated
# ``PLATFORM_API_BASE_URL`` (shared_utilities.service_urls); an unconfigured base
# disables the handoff (the object still completes, just unregistered).
ASSET_SERVICE_TIMEOUT = int(os.environ.get("ASSET_SERVICE_TIMEOUT", "10"))
# Trusted service identity the authorizer's IAM strategy maps to allowedActions
# (a SERVICE#uploads-service auth-table item granting assets:create is provisioned
# in the infra slice).
UPLOADS_SOURCE_SERVICE = os.environ.get("UPLOADS_SOURCE_SERVICE", "uploads-service")
