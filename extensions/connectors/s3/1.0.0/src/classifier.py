"""Object Classification Engine for S3 Connector.

Header-based detection using file magic bytes and extension fallback.
Classifies objects into major_type, subtype, and detects packages/sidecars.

When running in Lambda with the consolidated connector layer attached:
- ffprobe binary is at /opt/bin/ffprobe
- libmagic.so is at /opt/lib/libmagic.so.1
- magic database is at /opt/share/misc/magic.mgc
- libmediainfo.so is at /opt/lib/libmediainfo.so.0
- libqpdf.so is at /opt/lib/libqpdf.so.29
- Python packages: python-magic, pymediainfo, pikepdf

**Implements: through US-16.5**
"""

import json
import mimetypes
import os
import re
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

# Lambda layer paths for native binaries
FFPROBE_PATH = os.environ.get("FFPROBE_PATH", "/opt/bin/ffprobe")
MAGIC_FILE = os.environ.get("MAGIC", "/opt/share/misc/magic.mgc")

# Ensure /opt/bin is in PATH for ffprobe
_opt_bin = "/opt/bin"
if _opt_bin not in os.environ.get("PATH", ""):
    os.environ["PATH"] = f"{_opt_bin}:{os.environ.get('PATH', '')}"

# Ensure /opt/lib is in LD_LIBRARY_PATH for libmagic
_opt_lib = "/opt/lib"
if _opt_lib not in os.environ.get("LD_LIBRARY_PATH", ""):
    os.environ["LD_LIBRARY_PATH"] = (
        f"{_opt_lib}:{os.environ.get('LD_LIBRARY_PATH', '')}"
    )

# Set MAGIC env var for python-magic to find the database
if os.path.exists(MAGIC_FILE):
    os.environ["MAGIC"] = MAGIC_FILE

# Sidecar grouping is OFF by default. Detecting a sidecar (caption / metadata JSON)
# and tying it to a primary is content-association intelligence that belongs in a
# pipeline node — and grouping must never be inferred from "what the file is".
# Flip SIDECAR_DETECTION=true to re-enable the legacy connector-side detection
# (which emits grouping=companion + an advisory primary groupKey).
SIDECAR_DETECTION_ENABLED = (
    os.environ.get("SIDECAR_DETECTION", "false").lower() == "true"
)

# Maximum bytes to read for classification
HEADER_READ_BYTES = 524288  # 512KB

# Escalating head+tail window sizes (bytes) for ffprobe essence detection. A
# large container (notably an MXF whose essence/index live in body/footer
# partitions) can show "no essence" when only 512KB of head+tail is probed, which
# misgroups a normal master as a single-essence package member. When the initial
# 512KB probe finds no codecs we retry with progressively larger head+tail range
# reads — same get_object Range + ffprobe method, just more bytes — stopping as
# soon as essence is detected. 5MB is the ceiling: it comfortably crosses an MXF
# header partition into the first body partition without approaching a full
# download of a multi-GB object.
PROBE_ESCALATION_BYTES = (524288, 1048576, 5242880)  # 512KB, 1MB, 5MB

# Major type enum
MAJOR_TYPES = {
    "video",
    "audio",
    "image",
    "document",
    "archive",
    "project",
    "package",
    "metadata",
    "other",
}

# Extension to major_type mapping
EXTENSION_MAP: dict[str, tuple[str, str]] = {
    # Video
    ".mp4": ("video", "video/mp4"),
    ".mov": ("video", "video/quicktime"),
    ".avi": ("video", "video/x-msvideo"),
    ".mkv": ("video", "video/x-matroska"),
    ".webm": ("video", "video/webm"),
    ".wmv": ("video", "video/x-ms-wmv"),
    ".flv": ("video", "video/x-flv"),
    ".mxf": ("video", "video/mxf"),
    ".ts": ("video", "video/mp2t"),
    ".m2ts": ("video", "video/mp2t"),
    # Video — remaining MediaConvert-supported input containers (3.1.0):
    # 3GP/3G2, M4V/F4V (MP4 family), ASF, MPEG-1/MPEG-PS/MPEG-2 elementary,
    # AVCHD transport streams, DVD program streams, and Y4M raw video.
    ".3gp": ("video", "video/3gpp"),
    ".3g2": ("video", "video/3gpp2"),
    ".m4v": ("video", "video/x-m4v"),
    ".f4v": ("video", "video/mp4"),
    ".asf": ("video", "video/x-ms-asf"),
    ".mpg": ("video", "video/mpeg"),
    ".mpeg": ("video", "video/mpeg"),
    ".m2v": ("video", "video/mpeg"),
    ".mts": ("video", "video/mp2t"),
    ".vob": ("video", "video/mpeg"),
    ".y4m": ("video", "video/x-yuv4mpeg"),
    # Video — raw DV (DIF), NUT and RealMedia. libmagic calls them octet-stream or
    # application/*, so the extension decides. ffmpeg reads all of them; the
    # Default Video Pipeline sends what MediaConvert refuses through its ProRes
    # mezzanine.
    ".dv": ("video", "video/x-dv"),
    ".dif": ("video", "video/x-dv"),
    ".nut": ("video", "video/x-nut"),
    ".rm": ("video", "application/vnd.rn-realmedia"),
    ".rmvb": ("video", "application/vnd.rn-realmedia-vbr"),
    # Video — camera RAW (3.4.0). REDCODE RAW is NOT a MediaConvert/ffmpeg input:
    # the red-raw-video-pipeline decodes it with REDline into a ProRes mezzanine
    # first. The container format is normalised to "r3d" (see the R3D block in
    # classify_object) so triggers can filter on asset_sub_type "r3d".
    ".r3d": ("video", "video/x-red-r3d"),
    # Audio
    ".mp3": ("audio", "audio/mpeg"),
    ".wav": ("audio", "audio/wav"),
    ".flac": ("audio", "audio/flac"),
    ".aac": ("audio", "audio/aac"),
    ".ogg": ("audio", "audio/ogg"),
    ".m4a": ("audio", "audio/mp4"),
    ".wma": ("audio", "audio/x-ms-wma"),
    # Audio — additional common formats (3.1.0)
    ".aiff": ("audio", "audio/aiff"),
    ".aif": ("audio", "audio/aiff"),
    ".opus": ("audio", "audio/opus"),
    ".ac3": ("audio", "audio/ac3"),
    ".mka": ("audio", "audio/x-matroska"),
    ".amr": ("audio", "audio/amr"),
    # Image
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".png": ("image", "image/png"),
    ".gif": ("image", "image/gif"),
    ".webp": ("image", "image/webp"),
    ".svg": ("image", "image/svg+xml"),
    ".bmp": ("image", "image/bmp"),
    ".tiff": ("image", "image/tiff"),
    ".tif": ("image", "image/tiff"),
    ".exr": ("image", "image/x-exr"),
    ".sxr": ("image", "image/x-exr"),  # stereo EXR — same container, two views
    ".dpx": ("image", "image/x-dpx"),
    # Image — modern delivery formats (3.1.0). image-proxy >= 1.2.0 decodes ALL of
    # these: HEIC/HEIF/AVIF via libvips (libheif), and JXL/JP2/J2C/J2K via Pillow
    # (bundled OpenJPEG + pillow-jxl-plugin) because the pyvips-binary libvips has
    # no jxl/jp2k loader.
    ".heic": ("image", "image/heic"),
    ".heif": ("image", "image/heif"),
    ".avif": ("image", "image/avif"),
    ".avifs": ("image", "image/avif-sequence"),
    ".jxl": ("image", "image/jxl"),
    ".jp2": ("image", "image/jp2"),
    ".j2c": ("image", "image/jp2"),
    ".j2k": ("image", "image/jp2"),
    ".jpf": ("image", "image/jpx"),
    ".jpx": ("image", "image/jpx"),
    # Image — HDR / scene-linear formats. Radiance RGBE is decoded natively by
    # image-proxy (no library in the stack reads it), like DPX above.
    ".hdr": ("image", "image/vnd.radiance"),
    ".rgbe": ("image", "image/vnd.radiance"),
    # Image — remaining raster formats now decodable via Pillow in image-proxy
    # >= 1.2.0. Before that they classified as mediaType "other" (or as an image
    # with no working decoder), so no pipeline could produce a proxy for them.
    # Deliberately EXCLUDED as too ambiguous to claim by extension alone:
    # .rgb/.bw (SGI aliases vs headerless RGB dumps), .pic (Radiance vs Softimage
    # vs PICT — magic-sniffed by the node instead), and .cin (Cineon's header
    # layout differs from DPX and is not supported).
    ".tga": ("image", "image/x-tga"),
    ".dib": ("image", "image/bmp"),
    ".pcx": ("image", "image/x-pcx"),
    ".dds": ("image", "image/vnd-ms.dds"),
    ".sgi": ("image", "image/sgi"),
    ".ico": ("image", "image/x-icon"),
    ".qoi": ("image", "image/qoi"),
    ".ras": ("image", "image/x-cmu-raster"),
    ".xbm": ("image", "image/x-xbitmap"),
    ".xpm": ("image", "image/x-xpixmap"),
    # Netpbm family (PFM is a float format, so it is scene-linear like EXR/HDR).
    ".pbm": ("image", "image/x-portable-bitmap"),
    ".pgm": ("image", "image/x-portable-graymap"),
    ".ppm": ("image", "image/x-portable-pixmap"),
    ".pnm": ("image", "image/x-portable-anymap"),
    ".pfm": ("image", "image/x-portable-floatmap"),
    # JPEG / PNG aliases.
    ".jfif": ("image", "image/jpeg"),
    ".jpe": ("image", "image/jpeg"),
    ".apng": ("image", "image/apng"),
    # Photoshop is a self-contained raster image, not a multi-file project: its
    # layers are INTERNAL structure, and "is this one file or many?" is what the
    # separate `grouping` axis answers — unlike .prproj/.aep/.indd, which reference
    # external media and are flagged package_root by _detect_package_root.
    #
    # This also removes a real inconsistency: libmagic reports PSD as
    # "image/vnd.adobe.photoshop", and the content-detection path above maps any
    # image/* to major_type "image". So a real PSD already classified as an image
    # whenever magic was available, and only this extension fallback disagreed.
    # image-proxy >= 1.2.0 renders the flattened composite Photoshop embeds.
    #
    # ".psb" (Photoshop Big, version 2 of the same 8BPS container) is included
    # because image-proxy >= 1.2.0 decodes it via psd-tools. libmagic already
    # reported PSB as image/vnd.adobe.photoshop, so it was classifying as an image
    # with no decoder behind it — the same trap PSD was in.
    ".psd": ("image", "image/vnd.adobe.photoshop"),
    ".psb": ("image", "image/vnd.adobe.photoshop"),
    # Image — camera RAW (3.1.0). image-proxy >= 1.1.0 demosaics these via
    # rawpy/LibRaw. Set mirrors the node's RAW_EXTENSIONS.
    ".3fr": ("image", "image/x-hasselblad-3fr"),
    ".arw": ("image", "image/x-sony-arw"),
    ".cr2": ("image", "image/x-canon-cr2"),
    ".cr3": ("image", "image/x-canon-cr3"),
    ".crw": ("image", "image/x-canon-crw"),
    ".dcr": ("image", "image/x-kodak-dcr"),
    ".dng": ("image", "image/x-adobe-dng"),
    ".erf": ("image", "image/x-epson-erf"),
    ".fff": ("image", "image/x-hasselblad-fff"),
    ".iiq": ("image", "image/x-phaseone-iiq"),
    ".kdc": ("image", "image/x-kodak-kdc"),
    ".mef": ("image", "image/x-mamiya-mef"),
    ".mos": ("image", "image/x-leaf-mos"),
    ".mrw": ("image", "image/x-minolta-mrw"),
    ".nef": ("image", "image/x-nikon-nef"),
    ".nrw": ("image", "image/x-nikon-nrw"),
    ".orf": ("image", "image/x-olympus-orf"),
    ".pef": ("image", "image/x-pentax-pef"),
    ".raf": ("image", "image/x-fuji-raf"),
    ".rw2": ("image", "image/x-panasonic-rw2"),
    ".sr2": ("image", "image/x-sony-sr2"),
    ".srw": ("image", "image/x-samsung-srw"),
    ".x3f": ("image", "image/x-sigma-x3f"),
    # Additional LibRaw-supported RAW formats. ".raw" is deliberately excluded —
    # it is also used for headerless dumps, so claiming it as an image by
    # extension would misclassify non-image data.
    ".arq": ("image", "image/x-sony-arq"),
    ".bay": ("image", "image/x-casio-bay"),
    ".cap": ("image", "image/x-phaseone-cap"),
    ".cs1": ("image", "image/x-captureshop-cs1"),
    ".dcs": ("image", "image/x-kodak-dcs"),
    ".drf": ("image", "image/x-kodak-drf"),
    ".eip": ("image", "image/x-phaseone-eip"),
    ".gpr": ("image", "image/x-gopro-gpr"),
    ".k25": ("image", "image/x-kodak-k25"),
    ".kc2": ("image", "image/x-kodak-kc2"),
    ".mdc": ("image", "image/x-minolta-mdc"),
    ".pxn": ("image", "image/x-logitech-pxn"),
    ".qtk": ("image", "image/x-apple-qtk"),
    ".rdc": ("image", "image/x-dfm-rdc"),
    ".rwl": ("image", "image/x-leica-rwl"),
    ".rwz": ("image", "image/x-rawzor-rwz"),
    ".srf": ("image", "image/x-sony-srf"),
    ".sti": ("image", "image/x-sinar-sti"),
    # Document
    ".pdf": ("document", "application/pdf"),
    # Adobe Illustrator is a PDF container: since Illustrator 9 the native
    # artwork is stored as PDF "private data", and the PDF-compatible
    # representation (written by default) is what every other application
    # actually reads for placing, importing and printing.
    #
    # Mapped to application/pdf rather than an illustrator-specific subtype ON
    # PURPOSE: libmagic reports a PDF-compatible .ai as application/pdf, and the
    # content path turns that into mediaType document + format "pdf". Inventing a
    # different subtype here would recreate the very extension-vs-magic
    # disagreement this alignment removes — and it means .ai renders through the
    # existing document-proxy node (pypdfium2), with no new decoder needed.
    #
    # An .ai saved WITHOUT "Create PDF Compatible File" has no readable PDF
    # representation; no tool outside Illustrator can render it, so its proxy
    # generation legitimately fails rather than silently producing nothing.
    ".ai": ("document", "application/pdf"),
    ".doc": ("document", "application/msword"),
    ".docx": (
        "document",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    ".xls": ("document", "application/vnd.ms-excel"),
    ".xlsx": (
        "document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    ".ppt": ("document", "application/vnd.ms-powerpoint"),
    ".pptx": (
        "document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
    # Archive
    ".zip": ("archive", "application/zip"),
    ".tar": ("archive", "application/x-tar"),
    ".gz": ("archive", "application/gzip"),
    ".rar": ("archive", "application/x-rar-compressed"),
    # Project files
    # NOTE: neither .psd nor .ai is here. .psd is a self-contained raster image
    # (see the Image section). .ai is a PDF container (see the Document section).
    # What remains are the formats that genuinely reference EXTERNAL media, which
    # is what makes them projects rather than self-contained assets.
    ".indd": ("project", "adobe_indesign"),
    ".prproj": ("project", "adobe_premiere_project"),
    ".aep": ("project", "adobe_after_effects_project"),
    ".fcp": ("project", "final_cut_project"),
    # Blender scene — an authoring project file (Blender's internal DNA
    # format), not a portable interchange model; no pipeline triggers on it.
    ".blend": ("project", "blender_project"),
    # 3D — mediaType "model" (closed enum) so model pipelines can trigger on
    # detail.asset_type. (.stl is absent: the extension is shared by 3D meshes and
    # EBU STL subtitles, so it is decided from the header by _sniff_stl, 3.3.0.)
    ".obj": ("model", "model/obj"),
    ".fbx": ("model", "model/fbx"),
    ".gltf": ("model", "model/gltf+json"),
    ".glb": ("model", "model/gltf-binary"),
    ".usdz": ("model", "model/vnd.usdz+zip"),
    ".usd": ("model", "model/vnd.usd"),
    ".ply": ("model", "model/ply"),
    # COLLADA, 3MF (a zip container) and OFF meshes. Classified as "model" so they
    # are not mistaken for documents/archives; model-proxy fails them explicitly
    # (.dae/.3mf) or renders them (.off).
    ".dae": ("model", "model/dae"),
    ".3mf": ("model", "model/3mf"),
    ".off": ("model", "model/off"),
    # OBJ material library — a 3D-asset companion, not a text document. It is
    # NOT mediaType "model": it carries materials only (no geometry), so the
    # model pipelines (which feed the mesh to the proxy renderer) must not
    # trigger on it.
    ".mtl": ("other", "model/mtl"),
}

# RED camera clips (3.4.0). A RED camera records ONE clip as an ``.RDC`` folder
# holding spanned segments ``<clip>_001.R3D``, ``<clip>_002.R3D``, … (≈4 GB each);
# the R3D SDK opens the first and follows the rest by name. Only the FIRST segment
# is the video asset — it is what a RED pipeline hands to REDline, and REDline reads
# the whole clip from it. The continuation spans are components of that clip, not
# clips of their own: they classify as mediaType ``other`` / grouping
# ``package_member`` so a video trigger (asset_type video + asset_sub_type r3d)
# fires exactly once per clip, while every span is still catalogued and carries
# the clip's groupKey for a future merge step. The groupKey is the clip base
# (prefix + ``<clip>``), NOT the directory: an offload folder routinely holds many
# clips, and a directory key would group them all together.
_R3D_SEGMENT_RE = re.compile(r"^(?P<base>.+?)_(?P<index>\d{3})\.r3d$", re.IGNORECASE)
R3D_EXTENSIONS = {".r3d"}
#: RED look sidecar written next to a clip by camera / REDCINE-X.
R3D_LOOK_SIDECAR_EXTENSIONS = {".rmd"}


def _classify_r3d(key: str, filename: str, result: dict[str, Any]) -> None:
    """Apply the RED clip rules to an already-typed ``.r3d`` detection in place."""
    # REDCODE has no libmagic signature and ffprobe cannot demux it, so the
    # container is asserted from the format itself rather than probed; this is
    # what `_format_from` prefers, so the four-axis `format` reads "r3d".
    result["container_format"] = "r3d"
    result["mime_type"] = EXTENSION_MAP[".r3d"][1]
    result["confidence"] = "high"
    prefix = key.rsplit("/", 1)[0] + "/" if "/" in key else ""
    m = _R3D_SEGMENT_RE.match(filename)
    if not m:
        # Single-file clip (no span index): an ordinary standalone video.
        return
    group_key = f"{prefix}{m.group('base')}"
    if int(m.group("index")) <= 1:
        result["is_package_root"] = True
        result["package_type"] = "red_clip"
        result["package_key_hint"] = group_key
        return
    result["major_type"] = "other"
    result["is_multi_file"] = True
    result["package_type"] = "red_clip"
    result["package_key_hint"] = group_key


# glTF packages. A plain ``.gltf`` is a JSON manifest whose geometry lives in
# external ``.bin`` buffers, so the document and its buffers are ONE asset that
# happens to be spread over several objects — the same shape as an IMF/DCP
# package, and handled the same way (advisory package_root / package_member
# sharing the directory prefix as groupKey).
#
# ``.bin`` is deliberately NOT in EXTENSION_MAP: bare ``.bin`` is far more often
# firmware, a disk image or a headerless dump, and it carries no magic bytes to
# tell them apart. It is only treated as a buffer when a sibling glTF document
# NAMES it — i.e. the link is read out of file content, never guessed from the
# extension or from mere adjacency.
GLTF_DOCUMENT_EXTENSIONS = {".gltf"}
GLTF_BUFFER_EXTENSIONS = {".bin"}

#: Bounds on the sibling scan that finds a buffer's owning glTF document.
MAX_GLTF_SIBLING_KEYS = 1000
MAX_GLTF_DOCUMENT_PROBES = 8
MAX_GLTF_DOCUMENT_BYTES = 16 * 1024 * 1024

# Sidecar detection patterns
CAPTION_EXTENSIONS = {
    ".srt",
    ".vtt",
    ".ttml",
    ".dfxp",
    ".scc",
    ".smi",
    ".stl",
    ".itt",
    ".sbv",
    ".lrc",
    ".ass",
    ".ssa",
    ".sub",
}

# Caption formats that classify as mediaType "timed_text" even when sidecar
# detection is OFF (3.1.0). Without this, an uploaded .vtt/.srt lands as
# mediaType "other" and no caption-aware pipeline can trigger on it.
#
# 3.2.0 adds the subtitle formats that were falling through to the generic
# ``text/* -> document`` rule: iTunes Timed Text (``.itt`` — a TTML profile,
# sniffs as text/xml), YouTube SBV, LRC lyrics, SubStation Alpha (``.ass``/
# ``.ssa``) and MicroDVD/SubViewer (``.sub``). An .itt classified as a document
# got no proxy pipeline and rendered as a download card — for a subtitle.
#
# ``.stl`` is deliberately EXCLUDED: bare .stl is far more often a 3D mesh
# than an EBU subtitle, so it only classifies as captions through the
# sidecar naming-adjacency heuristic (when enabled).
STANDALONE_CAPTION_EXTENSIONS = {
    ".srt",
    ".vtt",
    ".ttml",
    ".dfxp",
    ".scc",
    ".smi",
    ".itt",
    ".sbv",
    ".lrc",
    ".ass",
    ".ssa",
    ".sub",
}
METADATA_EXTENSIONS = {".xmp"}
METADATA_SUFFIXES = {"_metadata.json", ".meta.json", ".sidecar.json"}
TECH_METADATA_SUFFIXES = {"_techmd.json", "_techmd.xml"}
AI_INSIGHT_SUFFIXES = {"_ai.json", "_analysis.json"}
QC_REPORT_SUFFIXES = {"_qc.json", "_qc.xml"}

# Package root detection
PACKAGE_PATTERNS = {
    "ASSETMAP": ("package", "dcp_asset_map"),
    "ASSETMAP.xml": ("package", "dcp_asset_map"),
    "CPL": ("package", "imf_cpl"),
    "PKL": ("package", "imf_pkl"),
}

# The closed mediaType vocabulary the Asset Service decision rule accepts.
# "model" included (origin/main 2ab670b4): major_type "model" maps directly even
# when the subtype is missing; the model/* subtype-prefix check below still
# catches MIME-only detections that resolved no major type at all.
_DIRECT_MEDIA = {"video", "audio", "image", "document", "archive", "project", "model"}


def _prefix_of(key: str) -> str:
    """Directory prefix of *key* (trailing slash), or "" for a top-level key."""
    return key.rsplit("/", 1)[0] + "/" if "/" in key else ""


def _external_gltf_refs(data: bytes) -> list[str]:
    """External file names a glTF document depends on, in document order.

    Only ``buffers[]`` and ``images[]`` carry external references. An entry is
    external when its ``uri`` is a plain relative name — embedded ``data:`` URIs
    and entries with no ``uri`` (GLB chunks, ``bufferView``-backed images) need
    no sibling file and are excluded, which is what keeps a self-contained
    ``.gltf`` classified as ``standalone``.

    Returns [] for anything unparseable (a truncated head read, a ``.glb``, or
    a malformed document) — the classifier then leaves grouping alone rather
    than guessing.
    """
    try:
        doc = json.loads(data.decode("utf-8"))
    except Exception:  # noqa: BLE001 — not parseable JSON: no refs to report
        return []
    if not isinstance(doc, dict):
        return []
    refs: list[str] = []
    for section in ("buffers", "images"):
        for entry in doc.get(section) or ():
            if not isinstance(entry, dict):
                continue
            uri = entry.get("uri")
            if isinstance(uri, str) and uri.strip() and not uri.startswith("data:"):
                refs.append(uri)
    return refs


def _gltf_owner_prefix(bucket: str, key: str, filename: str) -> str | None:
    """Package prefix when a sibling glTF document names *filename*, else None.

    Scans only the object's own prefix (one non-recursive ListObjectsV2) and then
    reads at most :data:`MAX_GLTF_DOCUMENT_PROBES` sibling ``.gltf`` documents to
    see whether any of them actually references this file. The same-basename
    candidate is probed first because Blender's "glTF Separate" export emits
    ``scene.gltf`` + ``scene.bin``; trimesh-style ``gltf_buffer_N.bin`` names
    carry no such hint and are found by the reference check.

    Every failure path returns None, which leaves the object classified exactly
    as it is today (``mediaType=other``, ``grouping=standalone``). A missing
    ``s3:ListBucket`` therefore degrades grouping, never ingestion.
    """
    prefix = _prefix_of(key)
    try:
        import boto3

        s3_client = boto3.client("s3")
        listing = s3_client.list_objects_v2(
            Bucket=bucket,
            Prefix=prefix,
            Delimiter="/",
            MaxKeys=MAX_GLTF_SIBLING_KEYS,
        )
    except Exception as e:  # noqa: BLE001 — no list access: keep today's behavior
        logger.debug(
            "glTF sibling scan unavailable, leaving buffer ungrouped",
            extra={"key": key, "error": str(e)},
        )
        return None

    stem = filename.rsplit(".", 1)[0].lower() if "." in filename else filename.lower()
    candidates: list[str] = []
    for entry in listing.get("Contents") or ():
        sibling = entry.get("Key") or ""
        sibling_name = sibling.rsplit("/", 1)[-1]
        if "." not in sibling_name:
            continue
        if f".{sibling_name.rsplit('.', 1)[-1].lower()}" not in GLTF_DOCUMENT_EXTENSIONS:
            continue
        if entry.get("Size") and entry["Size"] > MAX_GLTF_DOCUMENT_BYTES:
            continue
        candidates.append(sibling)
    if not candidates:
        return None
    # Same-basename document first, then document order.
    candidates.sort(key=lambda k: k.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower() != stem)

    for candidate in candidates[:MAX_GLTF_DOCUMENT_PROBES]:
        try:
            body = s3_client.get_object(Bucket=bucket, Key=candidate)["Body"].read(
                MAX_GLTF_DOCUMENT_BYTES
            )
        except Exception as e:  # noqa: BLE001 — unreadable sibling: try the next
            logger.debug(
                "glTF sibling unreadable", extra={"key": candidate, "error": str(e)}
            )
            continue
        referenced = {ref.rsplit("/", 1)[-1].lower() for ref in _external_gltf_refs(body)}
        if filename.lower() in referenced:
            logger.debug(
                "glTF buffer claimed by sibling document",
                extra={"key": key, "document": candidate, "groupKey": prefix},
            )
            return prefix
    return None


def _media_type_from(internal: dict[str, Any]) -> str:
    """Derive the closed-vocabulary mediaType from the internal detection.

    Content-derived (MIME/ffprobe), never from the extension alone. ``package`` and
    unknown collapse to ``other`` (their package nature is carried by ``grouping``).

    A resolved ``major_type`` always wins over the ``model/`` subtype prefix. That
    ordering matters for ``.mtl``: an OBJ material library IS ``model/mtl`` by MIME
    but carries no geometry, so the extension map deliberately types it ``other`` —
    letting the prefix win would trigger every model pipeline on a materials file.
    """
    mt = internal.get("major_type") or ""
    if mt in _DIRECT_MEDIA:
        return mt
    if mt == "metadata":
        return "timed_text" if internal.get("sidecar_type") == "captions" else "other"
    if mt in MAJOR_TYPES:
        # An explicit verdict — including the deliberate "other" of .mtl/package.
        return "other"
    # Nothing resolved a major type (MIME-only detection): fall back to the
    # model/* subtype prefix so model pipelines can still trigger.
    return "model" if (internal.get("subtype") or "").startswith("model/") else "other"


def _format_from(internal: dict[str, Any]) -> str | None:
    """Open-vocabulary format: ffprobe container → MIME subtype tail → guessed extension."""
    container = internal.get("container_format")
    if container:
        return str(container).lower()
    subtype = internal.get("subtype") or ""
    if subtype:
        return subtype.rsplit("/", 1)[-1].lower()
    ext = internal.get("guessed_extension_type")
    return str(ext).lower() if ext else None


def _grouping_from(internal: dict[str, Any]) -> tuple[str, str | None]:
    """Advisory grouping axis (never coalesces): standalone | package_root | package_member | companion."""
    if internal.get("is_package_root"):
        return "package_root", internal.get("package_key_hint")
    if internal.get("is_sidecar"):
        return "companion", internal.get("primary_key_hint")
    if internal.get("is_multi_file"):
        return "package_member", internal.get("package_key_hint")
    return "standalone", None


#: AppleSingle / AppleDouble magic numbers (RFC 1740). macOS writes an AppleDouble
#: "._<name>" file beside every file it copies to a volume without resource forks, so a
#: bucket filled from a Mac holds a "._clip.mov" next to each "clip.mov". It is a few KB
#: of Finder metadata, not media: libmagic reports it as application/octet-stream, the
#: extension fallback then typed it "video", and every one failed the video pipeline.
APPLE_DOUBLE_MAGIC = b"\x00\x05\x16\x07"
APPLE_SINGLE_MAGIC = b"\x00\x05\x16\x00"


def _apple_resource_fork(filename: str, head_bytes: bytes | None) -> dict[str, Any] | None:
    """The detection for an AppleDouble/AppleSingle file, or ``None``.

    Decided from the magic number. With no bytes to read (S3 read failed), the
    ``._`` name macOS always gives these files decides instead.
    """
    if head_bytes is not None:
        if head_bytes.startswith(APPLE_DOUBLE_MAGIC):
            mime = "multipart/appledouble"
        elif head_bytes.startswith(APPLE_SINGLE_MAGIC):
            mime = "application/applefile"
        else:
            return None
    elif filename.startswith("._"):
        mime = "multipart/appledouble"
    else:
        return None
    return {
        "major_type": "other",
        "subtype": mime,
        "mime_type": mime,
        "confidence": "high",
    }


def _to_three_axis(internal: dict[str, Any]) -> dict[str, Any]:
    """Project the internal detection onto the three-axis classification.

    The legacy ``major_type`` / ``subtype`` / ``is_sidecar`` / ``is_package_root`` fields are
    internal only and are NEVER returned — the output is ``mediaType × format × grouping``
    (+ optional ``groupKey`` and content-derived diagnostics for logs/metrics).
    """
    grouping, group_key = _grouping_from(internal)
    out: dict[str, Any] = {
        "mediaType": _media_type_from(internal),
        "format": _format_from(internal),
        "grouping": grouping,
        # diagnostics — content-derived signals, not part of the contract subset.
        "mimeType": internal.get("mime_type"),
        "confidence": internal.get("confidence"),
    }
    if group_key:
        out["groupKey"] = group_key
    for diag in (
        "container_format",
        "video_codec",
        "audio_codec",
        "duration_estimate",
        "stream_count",
    ):
        if internal.get(diag) is not None:
            out[diag] = internal[diag]
    return out


def classify_object(
    key: str,
    size: int | None = None,
    bucket: str | None = None,
    prefetched: bytes | None = None,
) -> dict[str, Any]:
    """Classify an S3 object using magic bytes, extension, and ffprobe.

    Args:
        key: S3 object key
        size: Object size in bytes (optional)
        bucket: S3 bucket name (optional, enables magic-byte detection)
        prefetched: The object's leading bytes, already read by the caller.
            Used for an in-progress multipart upload: the object does not exist yet,
            so it cannot be range-read, but the first part's bytes (S3 GetPart) are
            the object's head. When given, no S3 read is made for the object itself
            and ffprobe runs on these bytes alone (no tail, no escalation).

    Returns:
        Three-axis classification dict: ``mediaType`` (closed vocab) × ``format`` (open) ×
        ``grouping`` (+ optional ``groupKey`` and content-derived diagnostics). The legacy
        ``major_type`` / ``is_sidecar`` / ``is_package_root`` shape is NOT emitted.
    """
    filename = key.rsplit("/", 1)[-1] if "/" in key else key
    ext = ""
    if "." in filename:
        ext = "." + filename.rsplit(".", 1)[-1].lower()

    result: dict[str, Any] = {
        "major_type": "other",
        "subtype": "binary/unknown",
        "mime_type": "application/octet-stream",
        "confidence": "low",
        "guessed_extension_type": ext.lstrip(".") if ext else None,
        "is_multi_file": False,
        "is_package_root": False,
        "is_sidecar": False,
        "sidecar_type": None,
        "primary_key_hint": None,
        "package_type": None,
        "package_key_hint": None,
    }

    # Check for sidecar files first (OFF by default — see SIDECAR_DETECTION_ENABLED).
    # When disabled, a sidecar classifies as its plain type with grouping=standalone;
    # associating it to a primary is a pipeline concern, not the connector's.
    if SIDECAR_DETECTION_ENABLED:
        sidecar = _detect_sidecar(key, filename, ext)
        if sidecar:
            result.update(sidecar)
            result["confidence"] = "high"
            return _to_three_axis(result)

    # Standalone caption classification (3.1.0): caption formats classify as
    # mediaType "caption" regardless of sidecar detection. The extension is
    # decisive for these text formats (magic would only say "text/plain"), so
    # no S3 read is needed. Grouping stays "standalone" — associating a track
    # with a primary asset is a pipeline concern, not the connector's.
    if ext in STANDALONE_CAPTION_EXTENSIONS:
        fmt = ext.lstrip(".")
        result.update(
            {
                "major_type": "metadata",
                # Concrete text subtype (not the sidecar path's bare
                # "captions") so the format axis lands as "vtt"/"srt"/...
                # and asset_sub_type filters can distinguish caption formats.
                "subtype": f"text/{fmt}",
                "sidecar_type": "captions",
                "mime_type": f"text/{fmt}",
                "confidence": "high",
            }
        )
        return _to_three_axis(result)

    # Check for package root files
    package = _detect_package_root(key, filename)
    if package:
        result.update(package)
        result["confidence"] = "high"
        return _to_three_axis(result)

    # Extension-based classification (with optional magic-byte enhancement)
    head_bytes = None
    tail_bytes = None

    # Maximum file size for full download (for ffprobe accuracy)
    FULL_DOWNLOAD_THRESHOLD = 10 * 1024 * 1024  # 10MB

    # Attempt S3 range read for magic-byte detection
    if prefetched is not None:
        head_bytes = prefetched
    elif bucket:
        try:
            import boto3

            s3_client = boto3.client("s3")

            if size and size <= FULL_DOWNLOAD_THRESHOLD:
                # Small file — download entirely for accurate ffprobe analysis
                logger.debug(
                    "Downloading full file for classification",
                    extra={
                        "key": key,
                        "size": size,
                        "threshold": FULL_DOWNLOAD_THRESHOLD,
                    },
                )
                full_resp = s3_client.get_object(Bucket=bucket, Key=key)
                head_bytes = full_resp["Body"].read()
                tail_bytes = None  # Not needed — head_bytes has everything
            else:
                # Large file — use range reads (head + tail)
                head_resp = s3_client.get_object(
                    Bucket=bucket, Key=key, Range=f"bytes=0-{HEADER_READ_BYTES - 1}"
                )
                head_bytes = head_resp["Body"].read()
                if size and size >= HEADER_READ_BYTES * 2:
                    tail_resp = s3_client.get_object(
                        Bucket=bucket,
                        Key=key,
                        Range=f"bytes={size - HEADER_READ_BYTES}-{size}",
                    )
                    tail_bytes = tail_resp["Body"].read()
        except Exception as e:
            logger.debug(
                "S3 read failed, falling back to extension", extra={"error": str(e)}
            )

    # An AppleDouble "._" file is Finder metadata whatever its extension says.
    resource_fork = _apple_resource_fork(filename, head_bytes)
    if resource_fork:
        result.update(resource_fork)
        return _to_three_axis(result)

    # Primary detection: python-magic (if available and we have bytes)
    magic_detected = False
    if head_bytes:
        try:
            import magic

            combined = head_bytes + (tail_bytes or b"")
            mime_type = magic.from_buffer(combined, mime=True)
            magic_description = magic.from_buffer(combined)

            # Retry with head+tail if octet-stream and tail available
            if mime_type == "application/octet-stream" and tail_bytes:
                mime_type = magic.from_buffer(head_bytes + tail_bytes, mime=True)

            if mime_type != "application/octet-stream":
                result["mime_type"] = mime_type
                result["confidence"] = "high"
                result["magic_description"] = magic_description
                magic_detected = True

                # Derive major_type from MIME
                if mime_type.startswith("video/"):
                    result["major_type"] = "video"
                elif mime_type.startswith("audio/"):
                    result["major_type"] = "audio"
                elif mime_type.startswith("image/"):
                    result["major_type"] = "image"
                elif mime_type.startswith("model/"):
                    # A known extension mapping is more specific than the MIME
                    # family: .mtl sniffs as model/* but is deliberately typed
                    # "other" (materials only, no geometry).
                    result["major_type"] = (
                        EXTENSION_MAP[ext][0] if ext in EXTENSION_MAP else "model"
                    )
                elif mime_type.startswith("text/") and ext in EXTENSION_MAP:
                    # Text-BASED media formats (OBJ/MTL 3D models, SVG, GLTF…)
                    # sniff as generic text/*; a known extension mapping is more
                    # specific than "it's text", so it wins — otherwise every
                    # ASCII .obj classifies as "document" and the model
                    # pipelines never trigger.
                    result["major_type"] = EXTENSION_MAP[ext][0]
                    result["subtype"] = EXTENSION_MAP[ext][1]
                elif mime_type.startswith("text/") or mime_type == "application/pdf":
                    result["major_type"] = "document"
                elif mime_type.startswith("application/") and ext in EXTENSION_MAP:
                    result["major_type"] = EXTENSION_MAP[ext][0]
                    if result["major_type"] == "model":
                        # .3mf sniffs as application/zip and .dae as application/xml;
                        # keep the model format ("3mf"/"dae"), not the container's.
                        result["subtype"] = EXTENSION_MAP[ext][1]
                if result.get("subtype") in (None, "binary/unknown"):
                    result["subtype"] = mime_type
        except ImportError:
            logger.debug("python-magic not available, using extension-based detection")
        except Exception as e:
            logger.debug("Magic detection failed", extra={"error": str(e)})

    # Extension-based fallback (or primary if magic unavailable)
    if not magic_detected:
        if ext in EXTENSION_MAP:
            major_type, subtype = EXTENSION_MAP[ext]
            result["major_type"] = major_type
            result["subtype"] = subtype
            result["confidence"] = "medium"

            mime, _ = mimetypes.guess_type(filename)
            if mime:
                result["mime_type"] = mime
            else:
                result["mime_type"] = (
                    subtype if "/" in subtype else f"{major_type}/{subtype}"
                )
        else:
            mime, _ = mimetypes.guess_type(filename)
            if mime:
                result["mime_type"] = mime
                if mime.startswith("video/"):
                    result["major_type"] = "video"
                elif mime.startswith("audio/"):
                    result["major_type"] = "audio"
                elif mime.startswith("image/"):
                    result["major_type"] = "image"
                elif mime.startswith("text/"):
                    result["major_type"] = "document"
                result["subtype"] = mime
                result["confidence"] = "medium"

    # A .stl is decided by its header, overriding whatever magic or the extension
    # fallback made of it (magic calls a binary mesh octet-stream and an ASCII one text).
    if ext == ".stl":
        stl_kind = _sniff_stl(head_bytes, size)
        if stl_kind == "model":
            result.update(
                {
                    "major_type": "model",
                    "subtype": "model/stl",
                    "mime_type": "model/stl",
                    "confidence": "high",
                }
            )
        elif stl_kind == "timed_text":
            result.update(
                {
                    "major_type": "metadata",
                    "subtype": "text/stl",
                    "sidecar_type": "captions",
                    "mime_type": "application/x-ebu-stl",
                    "confidence": "high",
                }
            )

    # ffprobe enrichment for video/audio (if we have bytes)
    if result["major_type"] in ("video", "audio") and head_bytes:
        logger.debug(
            "Running ffprobe enrichment",
            extra={
                "key": key,
                "major_type": result["major_type"],
                "head_bytes_len": len(head_bytes),
                "tail_bytes_len": len(tail_bytes) if tail_bytes else 0,
                "ffprobe_path": FFPROBE_PATH,
                "ffprobe_exists": os.path.exists(FFPROBE_PATH),
            },
        )
        # Escalate the probe window (512KB -> 1MB -> 5MB head+tail) if the initial
        # slice shows no essence — a large MXF describes its streams in body/footer
        # partitions that a 512KB head+tail can miss, which is what misgrouped a
        # normal master as a single-essence package member. Same get_object Range +
        # ffprobe method, just more bytes, stopping as soon as a codec appears.
        if bucket and prefetched is None:
            try:
                import boto3

                _probe_s3 = boto3.client("s3")
                media_meta = _probe_media_escalating(
                    _probe_s3, bucket, key, size, head_bytes, tail_bytes
                )
            except Exception as e:  # noqa: BLE001 — fall back to the plain buffer probe
                logger.debug(
                    "escalating probe unavailable; using buffer probe",
                    extra={"key": key, "error": str(e)},
                )
                media_meta = _probe_media(head_bytes, tail_bytes)
        else:
            media_meta = _probe_media(head_bytes, tail_bytes)
        if media_meta:
            logger.debug(
                "ffprobe enrichment result",
                extra={
                    "key": key,
                    "container_format": media_meta.get("container_format"),
                    "video_codec": media_meta.get("video_codec"),
                    "audio_codec": media_meta.get("audio_codec"),
                    "duration_estimate": media_meta.get("duration_estimate"),
                    "stream_count": media_meta.get("stream_count"),
                },
            )
            result.update(media_meta)
        else:
            logger.debug("ffprobe returned empty result", extra={"key": key})

    # RED camera clips: container "r3d", spanned segments grouped per clip.
    if ext in R3D_EXTENSIONS:
        _classify_r3d(key, filename, result)

    # Check if this is a multi-file member (MXF tracks, J2C/J2K essence, etc.).
    # Carry the directory prefix as an advisory package groupKey so a later
    # validate-and-merge step can correlate members with their package root.
    # This never auto-merges — grouping is advisory (see registration decision rule).
    #
    # 3.1.0 refinement: a self-contained OP-1a MXF (ffprobe sees BOTH video and
    # audio essence in the one file) is a standalone asset, not a package
    # member — the blanket flag previously marked every .mxf as package_member,
    # which misgrouped ordinary broadcast masters. Single-essence MXF (video-
    # only / audio-only tracks, e.g. OP-Atom) and J2C/J2K frame essence keep
    # the advisory member flag.
    if ext in {".mxf", ".j2c", ".j2k"}:
        mxf_self_contained = (
            ext == ".mxf"
            and result.get("video_codec")
            and result.get("audio_codec")
        )
        if not mxf_self_contained:
            result["is_multi_file"] = True
            result["package_key_hint"] = (
                key.rsplit("/", 1)[0] + "/" if "/" in key else ""
            )

    # glTF packages (a .gltf document + its external .bin buffers / textures).
    #
    # Both sides are keyed by the DIRECTORY PREFIX, which is the only join key
    # available: exporters name buffers after the exporter, not the model
    # (trimesh emits gltf_buffer_0.bin), so there is no naming relationship to
    # exploit. That means a prefix holding two unrelated glTF models groups them
    # together — acceptable because grouping is advisory and never coalesces on
    # its own, and because one-directory-per-export is what every exporter does.
    #
    # The document stays mediaType "model" (it is the thing with the geometry, so
    # the model pipelines must still trigger on it) and only gains the package
    # flags. The buffers stay mediaType "other": like .mtl they carry no mesh, so
    # a pipeline must never run the proxy renderer over one.
    if ext in GLTF_DOCUMENT_EXTENSIONS:
        # Needs the bytes: only the document itself says whether its buffers are
        # external or embedded as data: URIs. Without a bucket (extension-only
        # path) or on a >10MB truncated head read, grouping is left standalone
        # rather than assumed.
        if head_bytes and _external_gltf_refs(head_bytes):
            result["is_package_root"] = True
            result["is_multi_file"] = True
            result["package_key_hint"] = _prefix_of(key)
    elif ext in GLTF_BUFFER_EXTENSIONS and bucket:
        owner_prefix = _gltf_owner_prefix(bucket, key, filename)
        if owner_prefix is not None:
            result.update(
                {
                    "major_type": "other",
                    "subtype": "model/gltf-buffer",
                    "mime_type": "application/octet-stream",
                    # High: a sibling document names this exact file. That is a
                    # content-derived verdict, not an extension guess — so the
                    # object stops being an unresolved mediaType=other that
                    # Human Review has to look at.
                    "confidence": "high",
                    "is_multi_file": True,
                    "package_key_hint": owner_prefix,
                }
            )

    three_axis = _to_three_axis(result)
    if three_axis["mediaType"] == "other" and three_axis.get("confidence") == "low":
        # Explicit unknown — registered as mediaType=other (the decision rule / Human
        # Review handles it server-side); never silently dropped.
        logger.info(
            "Object classification unresolved — emitting mediaType=other",
            extra={"key": key},
        )
    logger.debug(
        "Classified object",
        extra={
            "key": key,
            "mediaType": three_axis["mediaType"],
            "grouping": three_axis["grouping"],
            "confidence": three_axis.get("confidence"),
        },
    )
    return three_axis


#: EBU Tech 3264 STL: the GSI block's Disk Format Code at bytes 3-10, e.g. ``STL25.01``.
_EBU_STL_DFC = re.compile(rb"^STL\d\d\.01$")
#: A binary mesh STL: 80-byte header, uint32 triangle count, 50 bytes per triangle.
_STL_MESH_HEADER = 84
_STL_MESH_TRIANGLE = 50


def _sniff_stl(head: bytes | None, size: int | None) -> str | None:
    """Decide what a ``.stl`` is from its bytes: ``"model"``, ``"timed_text"`` or ``None``.

    The extension is shared by 3D meshes (stereolithography) and EBU STL subtitles, so it
    was kept out of both vocabularies and every STL classified as ``other`` — no 3D model
    pipeline ever saw one (found on the 3D test assets, 3.2.0). The formats are exactly
    distinguishable from the header:

    * **EBU subtitle** — the GSI block opens with a 3-byte code page and then the Disk
      Format Code ``STLnn.01`` at bytes 3-10.
    * **ASCII mesh** — ``solid <name>`` followed by ``facet`` rows.
    * **binary mesh** — an 80-byte header, a little-endian uint32 triangle count, and 50
      bytes per triangle, so the object size is exactly ``84 + 50 * count``. The size check
      is what makes this safe: a binary mesh whose header happens to begin with ``solid``
      (some exporters do that) still matches it, and an arbitrary blob does not.

    ``None`` when the bytes decide nothing (none read, or none of the three shapes).
    """
    if not head:
        return None
    if len(head) >= 11 and _EBU_STL_DFC.match(head[3:11]):
        return "timed_text"
    if size is not None and len(head) >= _STL_MESH_HEADER:
        count = int.from_bytes(head[80:84], "little")
        if size == _STL_MESH_HEADER + _STL_MESH_TRIANGLE * count:
            return "model"
    text = head[:4096].lstrip().lower()
    if text.startswith(b"solid") and b"facet" in text:
        return "model"
    return None


def _detect_sidecar(key: str, filename: str, ext: str) -> dict[str, Any] | None:
    """Detect if file is a sidecar and determine its type."""
    lower_filename = filename.lower()

    # Caption/subtitle sidecars
    if ext in CAPTION_EXTENSIONS:
        primary_hint = _strip_sidecar_extension(key, ext)
        return {
            "major_type": "metadata",
            "subtype": "captions",
            "mime_type": f"text/{ext.lstrip('.')}",
            "is_sidecar": True,
            "sidecar_type": "captions",
            "sidecar_scope": "asset",
            "primary_key_hint": primary_hint,
        }

    # XMP metadata
    if ext in METADATA_EXTENSIONS:
        primary_hint = _strip_sidecar_extension(key, ext)
        return {
            "major_type": "metadata",
            "subtype": "descriptive_metadata",
            "mime_type": "application/rdf+xml",
            "is_sidecar": True,
            "sidecar_type": "descriptive_metadata",
            "sidecar_scope": "asset",
            "primary_key_hint": primary_hint,
        }

    # Descriptive metadata JSON sidecars
    for suffix in METADATA_SUFFIXES:
        if lower_filename.endswith(suffix):
            primary_hint = key[: -len(suffix)] if key.lower().endswith(suffix) else key
            return {
                "major_type": "metadata",
                "subtype": "descriptive_metadata",
                "mime_type": "application/json",
                "is_sidecar": True,
                "sidecar_type": "descriptive_metadata",
                "sidecar_scope": "asset",
                "primary_key_hint": primary_hint,
            }

    # Technical metadata
    for suffix in TECH_METADATA_SUFFIXES:
        if lower_filename.endswith(suffix):
            primary_hint = key[: -len(suffix)] if key.lower().endswith(suffix) else key
            return {
                "major_type": "metadata",
                "subtype": "technical_metadata",
                "mime_type": "application/json"
                if suffix.endswith(".json")
                else "application/xml",
                "is_sidecar": True,
                "sidecar_type": "technical_metadata",
                "sidecar_scope": "asset",
                "primary_key_hint": primary_hint,
            }

    # AI insights
    for suffix in AI_INSIGHT_SUFFIXES:
        if lower_filename.endswith(suffix):
            primary_hint = key[: -len(suffix)] if key.lower().endswith(suffix) else key
            return {
                "major_type": "metadata",
                "subtype": "ai_insights",
                "mime_type": "application/json",
                "is_sidecar": True,
                "sidecar_type": "ai_insights",
                "sidecar_scope": "asset",
                "primary_key_hint": primary_hint,
            }

    # QC reports
    for suffix in QC_REPORT_SUFFIXES:
        if lower_filename.endswith(suffix):
            primary_hint = key[: -len(suffix)] if key.lower().endswith(suffix) else key
            return {
                "major_type": "metadata",
                "subtype": "qc_report",
                "mime_type": "application/json"
                if suffix.endswith(".json")
                else "application/xml",
                "is_sidecar": True,
                "sidecar_type": "qc_report",
                "sidecar_scope": "asset",
                "primary_key_hint": primary_hint,
            }

    return None


def _detect_package_root(key: str, filename: str) -> dict[str, Any] | None:
    """Detect if file is a package root (IMF, DCP, NLE project)."""
    for pattern, (major_type, subtype) in PACKAGE_PATTERNS.items():
        if filename == pattern or filename.upper() == pattern.upper():
            prefix = key.rsplit("/", 1)[0] + "/" if "/" in key else ""
            pkg_type = "dcp" if "dcp" in subtype else "imf"
            return {
                "major_type": major_type,
                "subtype": subtype,
                "mime_type": "application/xml",
                "is_package_root": True,
                "is_multi_file": True,
                "package_type": pkg_type,
                "package_key_hint": prefix,
            }

    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == ".prproj":
        return {
            "major_type": "project",
            "subtype": "adobe_premiere_project",
            "mime_type": "application/octet-stream",
            "is_package_root": True,
            "is_multi_file": True,
            "package_type": "adobe_project",
            "package_key_hint": key,
        }
    if ext == ".aep":
        return {
            "major_type": "project",
            "subtype": "adobe_after_effects_project",
            "mime_type": "application/octet-stream",
            "is_package_root": True,
            "is_multi_file": True,
            "package_type": "adobe_project",
            "package_key_hint": key,
        }

    return None


def _strip_sidecar_extension(key: str, ext: str) -> str:
    """Strip sidecar extension to derive primary key hint."""
    if key.lower().endswith(ext):
        base = key[: -len(ext)]
        if "." in base.rsplit("/", 1)[-1]:
            return base
    return key


def _probe_found_essence(media_meta: dict[str, Any] | None) -> bool:
    """True when a probe actually detected a media stream.

    The bug this guards against is a probe that "succeeds" (returns a dict) while
    seeing NO essence — a 512KB head+tail slice of a large MXF parses to zero
    streams. So "did it work" means a codec was found, not merely that ffprobe
    returned. Either a video or an audio codec is enough.
    """
    if not media_meta:
        return False
    return bool(media_meta.get("video_codec") or media_meta.get("audio_codec"))


def _probe_media_escalating(
    s3_client,
    bucket: str,
    key: str,
    size: int | None,
    head_bytes: bytes,
    tail_bytes: bytes | None,
) -> dict[str, Any]:
    """Probe media, escalating the head+tail window until essence is detected.

    Starts with the bytes already read (the 512KB window) and, if no essence is
    found, re-reads progressively larger head+tail windows (:data:`PROBE_ESCALATION_BYTES`
    — 512KB, 1MB, 5MB) via the SAME ``get_object`` Range reads and ffprobe path,
    stopping as soon as a codec appears. Returns the best probe result (the first
    with essence, else the last attempt's result). No presigned URL, no full
    download.
    """
    media_meta = _probe_media(head_bytes, tail_bytes)
    if _probe_found_essence(media_meta):
        return media_meta

    # Only escalation past what we already read helps, and only when we can range-read.
    already = len(head_bytes)
    for window in PROBE_ESCALATION_BYTES:
        if window <= already:
            continue  # not larger than the bytes we already probed
        if size and window * 2 >= size:
            # The escalated window would cover (nearly) the whole object; at that
            # point a single full read is simpler and equivalent. Stop escalating
            # rather than issue redundant overlapping ranges.
            break
        try:
            head_resp = s3_client.get_object(
                Bucket=bucket, Key=key, Range=f"bytes=0-{window - 1}"
            )
            new_head = head_resp["Body"].read()
            new_tail = None
            if size and size >= window * 2:
                tail_resp = s3_client.get_object(
                    Bucket=bucket, Key=key, Range=f"bytes={size - window}-{size}"
                )
                new_tail = tail_resp["Body"].read()
        except Exception as e:  # noqa: BLE001 — a failed larger read just ends escalation
            logger.debug(
                "escalated range read failed; keeping best probe so far",
                extra={"key": key, "window": window, "error": str(e)},
            )
            break

        attempt = _probe_media(new_head, new_tail)
        logger.debug(
            "escalated ffprobe attempt",
            extra={
                "key": key,
                "window": window,
                "video_codec": (attempt or {}).get("video_codec"),
                "audio_codec": (attempt or {}).get("audio_codec"),
                "stream_count": (attempt or {}).get("stream_count"),
            },
        )
        already = len(new_head)
        if _probe_found_essence(attempt):
            return attempt
        if attempt:
            media_meta = attempt  # keep the richest non-essence result as fallback

    return media_meta or {}


def _probe_media(head: bytes, tail: bytes | None) -> dict[str, Any]:
    """Run ffprobe on head+tail bytes to extract media metadata.

    Uses the ffprobe binary from the Lambda layer (/opt/bin/ffprobe)
    or falls back to system ffprobe if available.

    Returns dict with container_format, duration_estimate, stream_count,
    video_codec, audio_codec. Empty dict on failure.
    """
    import json as _json
    import subprocess
    import tempfile

    ffprobe_bin = FFPROBE_PATH if os.path.exists(FFPROBE_PATH) else "ffprobe"
    logger.debug(
        "ffprobe binary selection",
        extra={
            "selected_bin": ffprobe_bin,
            "opt_path_exists": os.path.exists(FFPROBE_PATH),
            "input_bytes": len(head) + len(tail or b""),
        },
    )

    with tempfile.NamedTemporaryFile(suffix=".probe") as f:
        f.write(head + (tail or b""))
        f.flush()
        try:
            result = subprocess.run(
                [  # nosemgrep: dangerous-subprocess-use-tainted-env-args -- list-form (no shell); ffprobe_bin is a fixed constant and the file arg is a system tempfile path, not attacker-named
                    ffprobe_bin,
                    "-v",
                    "quiet",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    f.name,
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            logger.debug(
                "ffprobe subprocess completed",
                extra={
                    "returncode": result.returncode,
                    "stdout_len": len(result.stdout) if result.stdout else 0,
                    "stderr_preview": (result.stderr or "")[:200],
                },
            )
            data = _json.loads(result.stdout) if result.stdout else {}
            streams = data.get("streams", [])
            fmt = data.get("format", {})

            # Log the full raw ffprobe output
            logger.debug("ffprobe raw format", extra={"format": fmt})
            for i, stream in enumerate(streams):
                logger.debug(f"ffprobe raw stream {i}", extra={"stream": stream})
            probe_result = {
                "container_format": fmt.get("format_name"),
                "duration_estimate": fmt.get("duration"),
                "stream_count": len(streams),
                "video_codec": next(
                    (
                        s["codec_name"]
                        for s in streams
                        if s.get("codec_type") == "video"
                    ),
                    None,
                ),
                "audio_codec": next(
                    (
                        s["codec_name"]
                        for s in streams
                        if s.get("codec_type") == "audio"
                    ),
                    None,
                ),
            }
            logger.debug("ffprobe parsed result", extra={"result": probe_result})
            return probe_result
        except subprocess.TimeoutExpired:
            logger.debug("ffprobe timed out after 5s")
            return {}
        except FileNotFoundError:
            logger.debug("ffprobe binary not found", extra={"bin": ffprobe_bin})
            return {}
        except _json.JSONDecodeError as e:
            logger.debug("ffprobe output not valid JSON", extra={"error": str(e)})
            return {}
        except OSError as e:
            logger.debug("ffprobe OS error", extra={"error": str(e)})
            return {}
        except Exception as e:
            logger.debug("ffprobe unexpected error", extra={"error": str(e)})
            return {}
