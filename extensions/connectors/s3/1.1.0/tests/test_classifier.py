import pytest
from src import classifier
from src.classifier import classify_object


def test_sidecar_detection_off_by_default():
    """A caption file is NOT a connector-side companion by default — grouping stays
    standalone with no groupKey. Associating it to a primary is a pipeline concern.
    (The classifier emits the three-axis shape, not the legacy is_sidecar.)"""
    r = classify_object("shots/a01.mp4.srt")
    assert r["grouping"] == "standalone"
    assert "groupKey" not in r
    assert "is_sidecar" not in r  # legacy field never emitted


def test_sidecar_detection_flag_can_be_flipped_on(monkeypatch):
    """SIDECAR_DETECTION=true restores connector-side detection: caption companion + groupKey."""
    monkeypatch.setattr(classifier, "SIDECAR_DETECTION_ENABLED", True)
    r = classify_object("shots/a01.mp4.srt")
    assert r["mediaType"] == "timed_text"
    assert r["grouping"] == "companion"
    assert r["groupKey"] == "shots/a01.mp4"


def test_package_member_carries_prefix_group_key():
    """A bare essence file gets the directory prefix as an advisory package groupKey."""
    r = classify_object("imf/title-v1/video.mxf")
    assert r["grouping"] == "package_member"
    assert r["groupKey"] == "imf/title-v1/"


def test_package_root_manifest_keyed_by_prefix():
    """A package manifest is keyed by its directory prefix (matches its members)."""
    r = classify_object("dcp/MOVIE/ASSETMAP")
    assert r["grouping"] == "package_root"
    assert r["groupKey"] == "dcp/MOVIE/"
    assert "is_package_root" not in r  # legacy field never emitted


def test_obj_extension_classifies_as_model_without_bytes():
    """No bucket → extension-only path: .obj is a 3D model, not a document.

    Translated from main to the three-axis output: the legacy
    ``major_type`` / ``subtype`` fields are internal-only now, so assert the
    public ``mediaType`` / ``format`` axes instead."""
    r = classify_object("cars/bugatti.obj")
    assert r["mediaType"] == "model"
    assert r["format"] == "obj"


def test_mtl_extension_is_not_a_document():
    """.mtl is an OBJ material companion (materials only, no geometry); it must
    never classify as a plain 'document' (it magic-sniffs as text/plain) — and it
    must not classify as a 'model' either, or every model pipeline would trigger
    on a materials file that has no mesh to render.

    The extension map types it explicitly as ``("other", "model/mtl")``; that
    explicit major type wins over the ``model/`` subtype prefix in
    ``_media_type_from``."""
    r = classify_object("cars/bugatti.mtl")
    assert r["mediaType"] == "other"
    assert r["format"] == "mtl"


@pytest.mark.parametrize("key", ["m/scene.dae", "m/part.3mf", "m/mesh.off", "m/SCENE.DAE"])
def test_dae_3mf_off_extension_classifies_as_model(key):
    """.dae/.3mf/.off are 3D models, not documents or archives (extension-only)."""
    r = classify_object(key)
    assert r["mediaType"] == "model"


@pytest.mark.parametrize(
    "key,sniffed,fmt",
    [
        ("m/scene.dae", "text/xml", "dae"),  # COLLADA is XML -> was "document"
        ("m/scene.dae", "application/xml", "dae"),
        ("m/part.3mf", "application/zip", "3mf"),  # 3MF is a zip -> was "archive"
        ("m/mesh.off", "text/plain", "off"),
    ],
)
def test_dae_3mf_off_win_over_sniffed_mime(monkeypatch, key, sniffed, fmt):
    """libmagic reports text/xml, application/zip or text/plain for these; the
    known extension must win so model pipelines see mediaType 'model'."""
    import sys
    import types

    data = b"x" * 64

    class _Body:
        def read(self):
            return data

    class _S3:
        def get_object(self, **kwargs):
            return {"Body": _Body()}

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: _S3()))
    monkeypatch.setitem(
        sys.modules,
        "magic",
        types.SimpleNamespace(from_buffer=lambda buf, mime=False: sniffed if mime else "x"),
    )
    r = classify_object(key, size=len(data), bucket="b")
    assert r["mediaType"] == "model"
    assert r["format"] == fmt


def test_blend_extension_classifies_as_project():
    r = classify_object("cars/bugatti.blend")
    assert r["mediaType"] == "project"
    assert r["format"] == "blender_project"


def test_text_sniffed_model_extension_keeps_model_type(monkeypatch, tmp_path):
    """Regression: ASCII OBJ files magic-sniff as text/plain; the generic
    text→document rule must NOT override a known model extension (a real
    bugatti.obj upload classified as 'document' and the model pipeline never
    triggered)."""
    import sys
    import types

    # Stub boto3 S3 read → ASCII OBJ bytes.
    obj_bytes = b"# Blender OBJ\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n" * 10

    class _Body:
        def __init__(self, data):
            self._data = data

        def read(self):
            return self._data

    class _S3:
        def get_object(self, **kwargs):
            return {"Body": _Body(obj_bytes)}

    boto3_stub = types.SimpleNamespace(client=lambda name: _S3())
    monkeypatch.setitem(sys.modules, "boto3", boto3_stub)

    # Stub python-magic → text/plain (what libmagic reports for ASCII OBJ).
    magic_stub = types.SimpleNamespace(
        from_buffer=lambda buf, mime=False: "text/plain" if mime else "ASCII text"
    )
    monkeypatch.setitem(sys.modules, "magic", magic_stub)

    r = classify_object("cars/bugatti.obj", size=len(obj_bytes), bucket="b")
    assert r["mediaType"] == "model"
    assert r["format"] == "obj"
    # magic's mime is still recorded as a diagnostic; the type mapping is corrected.
    assert r["mimeType"] == "text/plain"


# ---------------------------------------------------------------------------
# 3.1.0 — expanded format support
# ---------------------------------------------------------------------------


def test_standalone_caption_classifies_as_caption_when_sidecar_off():
    """3.1.0: caption formats classify as mediaType 'timed_text' with a concrete
    format even when sidecar detection is off (previously they fell through to
    'other'). Grouping stays standalone — association is a pipeline concern."""
    r = classify_object("captions/episode-01.vtt")
    assert r["mediaType"] == "timed_text"
    assert r["format"] == "vtt"
    assert r["grouping"] == "standalone"
    assert "groupKey" not in r


def test_all_standalone_caption_formats_map():
    for ext in ("srt", "vtt", "ttml", "dfxp", "scc", "smi"):
        r = classify_object(f"caps/track.{ext}")
        assert r["mediaType"] == "timed_text", ext
        assert r["format"] == ext, ext


# ---------------------------------------------------------------------------
# 3.2.0 — subtitle formats that fell through to `document`
# ---------------------------------------------------------------------------


def test_itt_classifies_as_timed_text_not_document():
    """3.2.0: iTunes Timed Text is a TTML profile. It sniffs as text/xml, so before
    this it fell to the generic ``text/* -> document`` rule — no caption-aware
    pipeline could trigger and the detail page offered a download card for a
    subtitle. The extension is decisive; the format axis is the extension."""
    r = classify_object("deliverables/episode-01_en.itt")
    assert r["mediaType"] == "timed_text"
    assert r["format"] == "itt"
    assert r["grouping"] == "standalone"


def test_320_subtitle_formats_map():
    for ext in ("itt", "sbv", "lrc", "ass", "ssa", "sub"):
        r = classify_object(f"caps/track.{ext}")
        assert r["mediaType"] == "timed_text", ext
        assert r["format"] == ext, ext


def test_extension_case_is_normalized_for_subtitles():
    r = classify_object("caps/TRACK.ITT")
    assert r["mediaType"] == "timed_text"
    assert r["format"] == "itt"


def test_bare_stl_is_not_a_caption():
    """.stl stays out of the standalone-caption set — a bare .stl is far more
    often a 3D mesh than an EBU subtitle. (It classifies via magic/extension
    fallbacks instead; without bytes it lands as 'other'.)"""
    r = classify_object("meshes/bracket.stl")
    assert r["mediaType"] != "timed_text"


def test_new_video_extensions_classify_as_video():
    """3.1.0: every MediaConvert-supported input container maps to video."""
    for ext in ("3gp", "3g2", "m4v", "f4v", "asf", "mpg", "mpeg", "m2v", "mts", "vob", "y4m"):
        r = classify_object(f"footage/clip.{ext}")
        assert r["mediaType"] == "video", ext


def test_dv_nut_and_realmedia_classify_as_video():
    """Raw DV, NUT and RealMedia are video ffmpeg reads (the Default Video Pipeline
    sends what MediaConvert refuses through its ProRes mezzanine)."""
    for ext in ("dv", "dif", "nut", "rm", "rmvb"):
        r = classify_object(f"footage/clip.{ext}")
        assert r["mediaType"] == "video", ext


def test_realmedia_sniffed_by_magic_stays_video(monkeypatch):
    """libmagic calls a .rm application/vnd.rn-realmedia; the extension map makes it
    video (an untyped application/* would land as other and start no pipeline)."""
    import sys
    import types

    class _Body:
        def read(self):
            return b".RMF" + b"\x00" * 64

    class _S3:
        def get_object(self, **kwargs):
            return {"Body": _Body()}

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: _S3()))
    monkeypatch.setitem(
        sys.modules,
        "magic",
        types.SimpleNamespace(
            from_buffer=lambda buf, mime=False: "application/vnd.rn-realmedia" if mime else "RealMedia file"
        ),
    )
    r = classify_object("footage/clip.rm", size=68, bucket="b")
    assert r["mediaType"] == "video"


def test_new_image_extensions_classify_as_image():
    """3.1.0: modern delivery formats + JPEG 2000 family map to image."""
    for ext in ("heic", "heif", "avif", "jxl", "jp2"):
        r = classify_object(f"photos/shot.{ext}")
        assert r["mediaType"] == "image", ext


def test_camera_raw_extensions_classify_as_image():
    """3.1.0: camera RAW classifies as image (image-proxy >= 1.1.0 demosaics
    these via rawpy/LibRaw)."""
    for ext in ("arw", "cr2", "cr3", "dng", "nef", "orf", "raf", "rw2", "iiq", "x3f"):
        r = classify_object(f"photos/raw/shot.{ext}")
        assert r["mediaType"] == "image", ext
        assert r["grouping"] == "standalone", ext


def test_hdr_formats_classify_as_image():
    """Radiance HDR + stereo EXR are decoded natively by image-proxy >= 1.2.0."""
    for ext in ("hdr", "rgbe", "sxr", "exr", "dpx"):
        r = classify_object(f"plates/frame.{ext}")
        assert r["mediaType"] == "image", ext
        assert r["grouping"] == "standalone", ext


def test_pillow_backed_raster_formats_classify_as_image():
    """Formats libvips cannot open but Pillow can — previously proxy-less."""
    for ext in (
        "tga",
        "dib",
        "pcx",
        "dds",
        "sgi",
        "ico",
        "qoi",
        "ras",
        "xbm",
        "xpm",
        "pbm",
        "pgm",
        "ppm",
        "pnm",
        "pfm",
        "jpf",
        "jpx",
        "avifs",
        "jfif",
        "jpe",
        "apng",
    ):
        r = classify_object(f"art/asset.{ext}")
        assert r["mediaType"] == "image", ext


def test_additional_libraw_extensions_classify_as_image():
    for ext in (
        "arq",
        "bay",
        "cap",
        "cs1",
        "dcs",
        "drf",
        "eip",
        "gpr",
        "k25",
        "kc2",
        "mdc",
        "pxn",
        "qtk",
        "rdc",
        "rwl",
        "rwz",
        "srf",
        "sti",
    ):
        r = classify_object(f"photos/raw/shot.{ext}")
        assert r["mediaType"] == "image", ext


def test_ambiguous_extensions_are_not_claimed_by_our_extension_map():
    """Guard against over-claiming: these collide with non-image uses.

    ``.raw`` is also a headerless dump, ``.pic`` is Radiance OR Softimage OR PICT
    (the node magic-sniffs it instead), ``.cin`` is Cineon whose header layout is
    not supported, and ``.rgb``/``.bw`` are SGI aliases that collide with raw RGB.

    Asserted against EXTENSION_MAP rather than ``classify_object`` output because
    the final fallback is ``mimetypes.guess_type``, whose answer depends on the
    host's mime.types database (macOS resolves ``.pic`` to image/x-pict; a Lambda
    on Amazon Linux may not). What we control — and therefore test — is that we do
    not claim them ourselves.
    """
    for ext in (".raw", ".pic", ".cin", ".rgb", ".bw"):
        assert ext not in classifier.EXTENSION_MAP, ext


def test_newly_claimed_image_extensions_are_in_the_extension_map():
    """The formats we DO claim must be explicit, not accidents of the host mime DB."""
    for ext in (".exr", ".sxr", ".hdr", ".rgbe", ".dpx", ".tga", ".qoi", ".pfm"):
        assert ext in classifier.EXTENSION_MAP, ext
        assert classifier.EXTENSION_MAP[ext][0] == "image", ext


def test_psd_classifies_as_image():
    """PSD is a self-contained raster image, not a multi-file project.

    Its layers are internal structure; the `grouping` axis is what answers "one
    file or many". This also matches the content-detection path, where libmagic
    reports image/vnd.adobe.photoshop and any image/* becomes mediaType image.
    """
    r = classify_object("design/poster.psd")
    assert r["mediaType"] == "image"
    assert r["grouping"] == "standalone"
    assert r["format"] == "vnd.adobe.photoshop"


def test_psd_extension_fallback_agrees_with_magic_detection():
    """Guard the inconsistency this fixed: both paths must yield mediaType image.

    The extension map is only consulted when magic is unavailable or returns
    octet-stream, so the two used to disagree for PSD — magic said image, the
    extension map said project.
    """
    assert classifier.EXTENSION_MAP[".psd"][0] == "image"
    assert classifier.EXTENSION_MAP[".psd"][1].startswith("image/")


def test_true_multi_file_projects_stay_projects():
    """Only the formats that genuinely reference EXTERNAL media stay projects."""
    for name, expected in (
        ("edits/cut.prproj", "project"),
        ("comps/shot.aep", "project"),
        ("layout/book.indd", "project"),
        ("scenes/set.blend", "project"),
    ):
        assert classify_object(name)["mediaType"] == expected, name


def test_ai_classifies_as_document():
    """.ai is a PDF container, so it is a document — and renders via document-proxy.

    Mapped to application/pdf deliberately: libmagic reports a PDF-compatible .ai
    as application/pdf, so the content path already yielded document + format
    "pdf". Any other subtype here would recreate the extension-vs-magic
    disagreement.
    """
    r = classify_object("art/logo.ai")
    assert r["mediaType"] == "document"
    assert r["format"] == "pdf"
    assert r["grouping"] == "standalone"


def test_ai_and_pdf_emit_the_same_sub_type():
    """Both must land on the document pipeline's single filter value."""
    assert classify_object("art/logo.ai")["format"] == classify_object("docs/a.pdf")["format"]


def test_psb_classifies_as_image():
    """Photoshop Big is decoded via psd-tools (Pillow's reader is version-1 only).

    libmagic already reported PSB as image/vnd.adobe.photoshop, so before a decoder
    existed it classified as an image whose pipeline could only fail.
    """
    r = classify_object("design/huge.psb")
    assert r["mediaType"] == "image"
    assert r["format"] == "vnd.adobe.photoshop"


def test_new_audio_extensions_classify_as_audio():
    for ext in ("aiff", "aif", "opus", "ac3", "mka", "amr"):
        r = classify_object(f"audio/track.{ext}")
        assert r["mediaType"] == "audio", ext


def test_j2c_essence_is_image_package_member():
    """3.1.0: J2C/J2K frame essence now carries mediaType image while keeping
    the advisory package-member grouping (DCP frame sequences)."""
    r = classify_object("dcp/MOVIE/frame_000001.j2c")
    assert r["mediaType"] == "image"
    assert r["grouping"] == "package_member"
    assert r["groupKey"] == "dcp/MOVIE/"


def _stub_s3_and_magic(monkeypatch, payload: bytes):
    """Stub boto3 (S3 range reads) + python-magic (octet-stream) for ffprobe-path tests."""
    import sys
    import types

    class _Body:
        def __init__(self, data):
            self._data = data

        def read(self):
            return self._data

    class _S3:
        def get_object(self, **kwargs):
            return {"Body": _Body(payload)}

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: _S3()))
    # libmagic reports application/octet-stream for MXF head bytes → the
    # extension mapping stays authoritative and ffprobe enrichment runs.
    monkeypatch.setitem(
        sys.modules,
        "magic",
        types.SimpleNamespace(
            from_buffer=lambda buf, mime=False: "application/octet-stream" if mime else "data"
        ),
    )


def test_self_contained_mxf_is_standalone(monkeypatch):
    """3.1.0: an OP-1a MXF where ffprobe sees BOTH video and audio essence is a
    self-contained standalone asset, not a package member."""
    _stub_s3_and_magic(monkeypatch, b"\x06\x0e\x2b\x34" + b"\x00" * 64)
    monkeypatch.setattr(
        classifier,
        "_probe_media",
        lambda head, tail: {
            "container_format": "mxf",
            "video_codec": "mpeg2video",
            "audio_codec": "pcm_s24le",
            "stream_count": 2,
        },
    )
    r = classify_object("masters/show-101.mxf", size=1024, bucket="b")
    assert r["mediaType"] == "video"
    assert r["grouping"] == "standalone"
    assert "groupKey" not in r


def test_single_essence_mxf_keeps_package_member(monkeypatch):
    """A video-only MXF track (e.g. OP-Atom essence) keeps the advisory
    package-member grouping with the directory groupKey."""
    _stub_s3_and_magic(monkeypatch, b"\x06\x0e\x2b\x34" + b"\x00" * 64)
    monkeypatch.setattr(
        classifier,
        "_probe_media",
        lambda head, tail: {
            "container_format": "mxf",
            "video_codec": "mpeg2video",
            "audio_codec": None,
            "stream_count": 1,
        },
    )
    r = classify_object("imf/title-v1/video.mxf", size=1024, bucket="b")
    assert r["mediaType"] == "video"
    assert r["grouping"] == "package_member"
    assert r["groupKey"] == "imf/title-v1/"


# ---------------------------------------------------------------------------
# glTF packages: a .gltf document + its external .bin buffers
# ---------------------------------------------------------------------------

_GLTF_EXTERNAL = (
    b'{"asset":{"version":"2.0"},'
    b'"buffers":[{"uri":"gltf_buffer_0.bin"},{"uri":"gltf_buffer_1.bin"}],'
    b'"images":[{"uri":"body.png"},{"bufferView":0}]}'
)
_GLTF_EMBEDDED = (
    b'{"asset":{"version":"2.0"},"buffers":[{"uri":"data:application/octet-stream;base64,AAAA"}]}'
)


def _stub_gltf_bucket(monkeypatch, objects: dict[str, bytes], *, can_list=True):
    """Stub boto3 with a tiny in-memory bucket supporting list + get.

    Records every call so the tests can assert the scan is bounded to the
    object's own prefix.
    """
    import sys
    import types

    calls: dict[str, list] = {"list": [], "get": []}

    class _Body:
        def __init__(self, data):
            self._data = data

        def read(self, amt=None):
            return self._data if amt is None else self._data[:amt]

    class _S3:
        def list_objects_v2(self, **kwargs):
            if not can_list:
                raise RuntimeError("AccessDenied: s3:ListBucket")
            calls["list"].append(kwargs)
            prefix = kwargs.get("Prefix", "")
            delimiter = kwargs.get("Delimiter")
            contents = []
            for key, data in objects.items():
                if not key.startswith(prefix):
                    continue
                if delimiter and delimiter in key[len(prefix) :]:
                    continue
                contents.append({"Key": key, "Size": len(data)})
            return {"Contents": contents}

        def get_object(self, **kwargs):
            calls["get"].append(kwargs["Key"])
            key = kwargs["Key"]
            if key not in objects:
                raise RuntimeError(f"NoSuchKey: {key}")
            return {"Body": _Body(objects[key]), "ContentLength": len(objects[key])}

    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda n: _S3()))
    # Raw buffer bytes and glTF JSON both sniff as generic types; the extension
    # mapping / package logic is what is under test here.
    monkeypatch.setitem(
        sys.modules,
        "magic",
        types.SimpleNamespace(
            from_buffer=lambda buf, mime=False: "application/octet-stream" if mime else "data"
        ),
    )
    return calls


def _classify_gltf_document(payload: bytes):
    """Classify a .gltf document standing alone in its prefix."""
    monkeypatch = pytest.MonkeyPatch()
    try:
        _stub_gltf_bucket(monkeypatch, {"models/cube/cube.gltf": payload})
        return classify_object("models/cube/cube.gltf", size=len(payload), bucket="b")
    finally:
        monkeypatch.undo()


def test_gltf_with_external_buffers_is_a_package_root():
    """A .gltf that references external buffers is the root of a multi-object
    asset, keyed by its directory prefix — while staying mediaType model so the
    3D pipelines still trigger on it."""
    r = _classify_gltf_document(_GLTF_EXTERNAL)
    assert r["mediaType"] == "model"
    assert r["grouping"] == "package_root"
    assert r["groupKey"] == "models/cube/"


def test_self_contained_gltf_stays_standalone():
    """Embedded data: URIs mean there is nothing to group with."""
    r = _classify_gltf_document(_GLTF_EMBEDDED)
    assert r["mediaType"] == "model"
    assert r["grouping"] == "standalone"
    assert "groupKey" not in r


def test_gltf_without_bytes_is_not_assumed_to_be_a_package():
    """Extension-only path (no bucket): only the document can say whether its
    buffers are external, so grouping is left alone rather than guessed."""
    r = classify_object("models/cube/cube.gltf")
    assert r["mediaType"] == "model"
    assert r["grouping"] == "standalone"


def test_bin_buffer_named_by_a_sibling_gltf_becomes_a_package_member(monkeypatch):
    """The headline case: gltf_buffer_0.bin shares the .gltf's groupKey.

    The buffer carries no geometry, so it must NOT become mediaType model — like
    .mtl it stays "other" and no model pipeline triggers on it.
    """
    calls = _stub_gltf_bucket(
        monkeypatch,
        {
            "models/cube/cube.gltf": _GLTF_EXTERNAL,
            "models/cube/gltf_buffer_0.bin": b"\x00" * 32,
        },
    )
    r = classify_object("models/cube/gltf_buffer_0.bin", size=32, bucket="b")

    assert r["mediaType"] == "other"
    assert r["format"] == "gltf-buffer"
    assert r["grouping"] == "package_member"
    assert r["groupKey"] == "models/cube/"
    assert r["confidence"] == "high"
    # The scan stayed inside the object's own prefix and did not recurse.
    assert calls["list"][0]["Prefix"] == "models/cube/"
    assert calls["list"][0]["Delimiter"] == "/"


def test_buffer_and_document_share_one_group_key(monkeypatch):
    """Both halves must agree, or nothing downstream can collapse them."""
    objects = {
        "models/cube/cube.gltf": _GLTF_EXTERNAL,
        "models/cube/gltf_buffer_1.bin": b"\x01" * 16,
    }
    _stub_gltf_bucket(monkeypatch, objects)
    doc = classify_object("models/cube/cube.gltf", size=len(_GLTF_EXTERNAL), bucket="b")
    buf = classify_object("models/cube/gltf_buffer_1.bin", size=16, bucket="b")

    assert doc["groupKey"] == buf["groupKey"] == "models/cube/"
    assert (doc["grouping"], buf["grouping"]) == ("package_root", "package_member")


def test_unreferenced_bin_is_left_generic(monkeypatch):
    """A .bin the sibling glTF does not name is not a buffer — firmware next to a
    model must keep today's ungrouped mediaType=other."""
    _stub_gltf_bucket(
        monkeypatch,
        {
            "models/cube/cube.gltf": _GLTF_EXTERNAL,
            "models/cube/firmware.bin": b"\xde\xad\xbe\xef" * 8,
        },
    )
    r = classify_object("models/cube/firmware.bin", size=32, bucket="b")

    assert r["mediaType"] == "other"
    assert r["grouping"] == "standalone"
    assert "groupKey" not in r


def test_bin_with_no_gltf_sibling_is_left_generic(monkeypatch):
    """No glTF in the prefix at all → nothing to link to."""
    _stub_gltf_bucket(monkeypatch, {"firmware/v2/image.bin": b"\x00" * 64})
    r = classify_object("firmware/v2/image.bin", size=64, bucket="b")

    assert r["mediaType"] == "other"
    assert r["grouping"] == "standalone"
    assert "groupKey" not in r


def test_bin_grouping_degrades_when_listing_is_denied(monkeypatch):
    """A role without s3:ListBucket loses grouping, never ingestion."""
    _stub_gltf_bucket(
        monkeypatch,
        {
            "models/cube/cube.gltf": _GLTF_EXTERNAL,
            "models/cube/gltf_buffer_0.bin": b"\x00" * 32,
        },
        can_list=False,
    )
    r = classify_object("models/cube/gltf_buffer_0.bin", size=32, bucket="b")

    assert r["mediaType"] == "other"
    assert r["grouping"] == "standalone"


def test_same_basename_document_is_probed_first(monkeypatch):
    """Blender's "glTF Separate" layout (scene.gltf + scene.bin) must not pay for
    reading every other document in the prefix."""
    named = b'{"buffers":[{"uri":"scene.bin"}]}'
    other = b'{"buffers":[{"uri":"aaa_other.bin"}]}'
    calls = _stub_gltf_bucket(
        monkeypatch,
        {
            "models/aaa.gltf": other,
            "models/scene.gltf": named,
            "models/scene.bin": b"\x00" * 8,
        },
    )
    r = classify_object("models/scene.bin", size=8, bucket="b")

    assert r["grouping"] == "package_member"
    assert r["groupKey"] == "models/"
    # scene.gltf answered on the first probe; aaa.gltf was never read.
    probed = [key for key in calls["get"] if key.endswith(".gltf")]
    assert probed == ["models/scene.gltf"]


def test_bin_is_not_claimed_by_the_extension_map():
    """Guard against over-claiming: .bin must only ever be a glTF buffer through
    the sibling-reference check, never by extension alone."""
    assert ".bin" not in classifier.EXTENSION_MAP


def test_external_gltf_refs_ignores_embedded_and_uriless_entries():
    assert classifier._external_gltf_refs(_GLTF_EMBEDDED) == []
    assert classifier._external_gltf_refs(_GLTF_EXTERNAL) == [
        "gltf_buffer_0.bin",
        "gltf_buffer_1.bin",
        "body.png",
    ]
    # A truncated head read or a .glb yields no refs instead of raising.
    assert classifier._external_gltf_refs(b'{"buffers":[{"uri":"a.bi') == []
    assert classifier._external_gltf_refs(b"glTF\x02\x00\x00\x00") == []


# ---------------------------------------------------------------------------
# 3.3.0 — .stl is decided by its header (3D mesh vs EBU STL subtitle)
# ---------------------------------------------------------------------------

_FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


def _ebu_stl() -> bytes:
    """A minimal EBU Tech 3264 file: 1024-byte GSI block (code page, DFC STL25.01, …)."""
    gsi = bytearray(b" " * 1024)
    gsi[0:3] = b"850"
    gsi[3:11] = b"STL25.01"
    return bytes(gsi) + b"\x00" * 128  # one TTI block


def _ascii_stl() -> bytes:
    return (
        b"solid tetra\n"
        b"  facet normal 0 0 1\n    outer loop\n"
        b"      vertex 0 0 0\n      vertex 1 0 0\n      vertex 0 1 0\n"
        b"    endloop\n  endfacet\n"
        b"endsolid tetra\n"
    )


def _classify_stl(payload: bytes, key: str = "parts/thing.stl"):
    monkeypatch = pytest.MonkeyPatch()
    try:
        _stub_gltf_bucket(monkeypatch, {key: payload})
        return classify_object(key, size=len(payload), bucket="b")
    finally:
        monkeypatch.undo()


def test_a_binary_mesh_stl_is_a_model():
    """A real binary STL (the 3D test assets' bracket) reaches the model pipeline."""
    r = _classify_stl((_FIXTURES / "bracket-mount-binary.stl").read_bytes())
    assert r["mediaType"] == "model"
    assert r["format"] == "stl"


def test_an_ascii_mesh_stl_is_a_model():
    r = _classify_stl(_ascii_stl())
    assert r["mediaType"] == "model"


def test_a_binary_mesh_whose_header_says_solid_is_still_a_model():
    """Some exporters write 'solid' into the binary header; the size rule still decides."""
    import struct

    header = b"solid exported-by-some-tool".ljust(80, b" ")
    triangle = struct.pack("<12fH", *([0.0] * 12), 0)
    r = _classify_stl(header + struct.pack("<I", 2) + triangle * 2)
    assert r["mediaType"] == "model"


def test_an_ebu_stl_is_a_subtitle():
    r = _classify_stl(_ebu_stl(), key="subs/episode.stl")
    assert r["mediaType"] == "timed_text"
    assert r["format"] == "stl"


def test_an_stl_the_header_cannot_decide_is_other():
    r = _classify_stl(b"\x01\x02\x03 not a mesh and not a subtitle " * 4)
    assert r["mediaType"] == "other"


@pytest.mark.parametrize("name", ["ebu-basic.stl", "ebu-writing.stl", "ebu-invalid-country.stl"])
def test_real_ebu_stl_files_are_subtitles(name):
    """Real EBU STL output (STL30.01, code page 437) — including one whose GSI carries an
    invalid country of origin, which is irrelevant to classification."""
    r = _classify_stl((_FIXTURES / name).read_bytes(), key=f"subs/{name}")
    assert r["mediaType"] == "timed_text"
    assert r["format"] == "stl"


# ---------------------------------------------------------------------------
# RED camera clips (.R3D) — red-raw-video-pipeline
# ---------------------------------------------------------------------------


def test_r3d_first_segment_is_the_video_clip():
    """`<clip>_001.R3D` is the asset a RED pipeline transcodes: video, container r3d,
    package_root keyed by the CLIP (prefix + base), not the folder."""
    r = classify_object("offload/A001/A001_C001_0101AB.RDC/A001_C001_0101AB_001.R3D")
    assert r["mediaType"] == "video"
    assert r["format"] == "r3d"
    assert r["mimeType"] == "video/x-red-r3d"
    assert r["grouping"] == "package_root"
    assert r["groupKey"] == "offload/A001/A001_C001_0101AB.RDC/A001_C001_0101AB"


def test_r3d_continuation_span_is_a_member_not_a_second_clip():
    """`_002+` spans are components of the clip REDline reads from the first
    segment. They must NOT classify as video or a video trigger would fire once
    per span; they stay catalogued as package members with the clip's groupKey."""
    r = classify_object("offload/A001/A001_C001_0101AB.RDC/A001_C001_0101AB_003.R3D")
    assert r["mediaType"] == "other"
    assert r["format"] == "r3d"
    assert r["grouping"] == "package_member"
    assert r["groupKey"] == "offload/A001/A001_C001_0101AB.RDC/A001_C001_0101AB"


def test_r3d_two_clips_in_one_folder_do_not_share_a_group_key():
    a = classify_object("day1/A001_C001_0101AB_001.R3D")
    b = classify_object("day1/A001_C002_0101AB_001.R3D")
    assert a["groupKey"] != b["groupKey"]


def test_r3d_single_file_clip_is_standalone_video():
    r = classify_object("clips/interview.r3d")
    assert r["mediaType"] == "video"
    assert r["format"] == "r3d"
    assert r["grouping"] == "standalone"
    assert "groupKey" not in r


def test_r3d_container_wins_over_a_failed_ffprobe(monkeypatch):
    """ffprobe cannot demux REDCODE and libmagic has no signature for it; with
    bytes in hand the classification must still say video / r3d, not other."""
    _stub_s3_and_magic(monkeypatch, b"RED2" + b"\x00" * 64)
    monkeypatch.setattr(classifier, "_probe_media", lambda head, tail: {})
    r = classify_object("x/A001_C001_0101AB_001.R3D", size=4_000_000_000, bucket="b")
    assert r["mediaType"] == "video"
    assert r["format"] == "r3d"
    assert r["grouping"] == "package_root"


# AppleDouble "._" files: Finder metadata macOS writes beside each copied file. Seen
# on a dev deployment: negative/._appledouble_stub.mov typed "video" by its extension
# (libmagic says application/octet-stream) and failed the video pipeline.
_APPLE_DOUBLE_HEAD = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        " + b"\x00" * 64


def test_an_appledouble_file_is_not_media_whatever_its_extension():
    for key in ("negative/._appledouble_stub.mov", "shoot/._A001.mp4", "stills/._IMG_1.jpg"):
        r = classify_object(key, size=4124, bucket="b", prefetched=_APPLE_DOUBLE_HEAD)
        assert r["mediaType"] == "other", key
        assert r["format"] == "appledouble"
        assert r["mimeType"] == "multipart/appledouble"


def test_an_applesingle_file_is_not_media():
    head = b"\x00\x05\x16\x00\x00\x02\x00\x00" + b"\x00" * 64
    r = classify_object("x/clip.mov", size=200, bucket="b", prefetched=head)
    assert r["mediaType"] == "other"
    assert r["format"] == "applefile"


def test_a_dot_underscore_name_alone_decides_when_no_bytes_could_be_read():
    assert classify_object("shoot/._A001.mov")["mediaType"] == "other"


def test_real_media_with_a_dot_underscore_name_is_still_media():
    mp4_head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
    r = classify_object("shoot/._A001.mp4", size=len(mp4_head), bucket="b", prefetched=mp4_head)
    assert r["mediaType"] == "video"


def test_a_plain_mov_name_without_bytes_is_still_video():
    assert classify_object("shoot/A001.mov")["mediaType"] == "video"
