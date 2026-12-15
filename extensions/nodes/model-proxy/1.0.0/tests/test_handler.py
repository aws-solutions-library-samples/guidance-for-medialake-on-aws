"""Unit tests for the model-proxy node handler.

trimesh and the thumbnail rasterizer are injected via fakes (``_load_trimesh``
and ``_render_thumbnail_webp`` are monkeypatched) so the handler tests run
without numpy/Pillow/trimesh installed. The real rasterizer has its own test,
skipped automatically when numpy/Pillow are unavailable.
"""

from __future__ import annotations

import io
import json
import logging
from types import SimpleNamespace

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeMesh:
    vertices = [[0, 0, 0], [1, 0, 0], [0, 1, 0]]
    faces = [[0, 1, 2]]


class _FakeScene:
    def __init__(self) -> None:
        self.export_calls: list[str] = []

    def export(self, file_type: str) -> bytes:
        self.export_calls.append(file_type)
        return b"GLBBYTES"

    def to_mesh(self) -> _FakeMesh:
        return _FakeMesh()


class _FakeTrimesh:
    def __init__(self) -> None:
        self.scene = _FakeScene()
        self.load_calls: list[dict] = []

    def load(self, file_obj, *, file_type, force, process, resolver=None):
        self.load_calls.append(
            {
                "file_type": file_type,
                "force": force,
                "process": process,
                "has_resolver": resolver is not None,
            }
        )
        return self.scene


class _FakeS3Client:
    def __init__(self) -> None:
        self.put_calls: list[dict] = []

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"Body": io.BytesIO(b"OBJSOURCE"), "_bucket": Bucket, "_key": Key}

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        return {}


class _FakeS3:
    """Records publish_managed_bytes calls (the sanctioned publish path)."""

    def __init__(self) -> None:
        self.client = _FakeS3Client()
        self.published: list[dict] = []

    def publish_managed_bytes(
        self,
        *,
        instance_id: str,
        name: str,
        body: bytes,
        content_type: str,
        destination_uri: str,
    ) -> str:
        self.published.append(
            {
                "instance_id": instance_id,
                "name": name,
                "body": body,
                "content_type": content_type,
                "destination_uri": destination_uri,
            }
        )
        return destination_uri


#: The asset every handler-level test in this file runs on.
ASSET_ID = "a-1"


class _FakeSubject:
    """A ResolvedSubject stand-in: what the middleware hands a declaring node."""

    def __init__(self, asset_id: str, uri: str) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self):
        return SimpleNamespace(component_id="comp-1", role="primary", uri=self._uri)


class _FakeAssets:
    """Stands in for ctx.assets when a node resolves an explicit config asset_id."""

    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self, uri: str = "s3://src/resolved.obj") -> None:
        self._uri = uri
        self.calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


def _ctx(
    config: dict, *, subject_uri: str | None = "s3://src/o.obj", asset_id: str = ASSET_ID
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="model-proxy",
        instance_id="n_mdl0001",
        version="1.1.0",
        config=config,
        s3=_FakeS3(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    # The middleware resolves the subject from the manifest's consumes.accepts
    # BEFORE the handler runs, so a handler-level test starts from a resolved
    # subject rather than from a location on some upstream payload.
    # The subject is the asset the test is ABOUT. Default it from config.asset_id so a
    # test that names an asset there automatically gets a matching subject — otherwise
    # the handler sees subject.asset_id != asset_id and falls through to the
    # explicit-asset_id resolve path, reading different bytes than the test set up.
    _subject_asset = config.get("asset_id") or asset_id
    ctx.subject = _FakeSubject(_subject_asset, subject_uri) if subject_uri else None
    ctx.assets = _FakeAssets()
    return ctx


@pytest.fixture()
def fake_trimesh(monkeypatch) -> _FakeTrimesh:
    fake = _FakeTrimesh()
    captured_encode = fake.captured_encode = {}
    monkeypatch.setattr(h, "_load_trimesh", lambda: fake)
    monkeypatch.setattr(
        h,
        "_render_thumbnail_webp",
        # `lossless` is captured so a test can assert the handler asks for a lossless
        # thumbnail; the default must be True.
        lambda vertices, faces, *, dimension, quality, lossless=None, face_colors=None: (
            captured_encode.update(
                dimension=dimension,
                quality=quality,
                lossless=lossless,
                face_colors=face_colors,
            )
            or b"WEBPTHUMB"
        ),
    )
    return fake


# ---------------------------------------------------------------------------
# Format gating
# ---------------------------------------------------------------------------


class TestFormatGating:
    @pytest.mark.parametrize("ext", ["fbx", "usdz", "blend", "max", "dae", "3mf"])
    def test_proprietary_formats_raise_clear_error(self, fake_trimesh, ext):
        ctx = _ctx({"asset_id": "a-1"}, subject_uri=f"s3://src/model.{ext}")
        with pytest.raises(h.UnsupportedModelFormatError, match="proprietary"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))

    def test_unknown_extension_raises(self, fake_trimesh):
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/model.xyz")
        with pytest.raises(h.UnsupportedModelFormatError, match="Unrecognized"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))


# ---------------------------------------------------------------------------
# Handler happy path
# ---------------------------------------------------------------------------


class TestHandler:
    def test_writes_glb_and_thumbnail_and_returns_components(self, fake_trimesh):
        ctx = _ctx(
            {"asset_id": "asset-123", "thumbnail_dimension": 256},
            subject_uri="s3://src/original.obj",
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        # trimesh loaded the source as a scene with the right file_type, and a
        # sidecar resolver so OBJ/glTF sources can reach their .mtl/textures.
        assert fake_trimesh.load_calls == [
            {"file_type": "obj", "force": "scene", "process": False, "has_resolver": True}
        ]
        assert fake_trimesh.scene.export_calls == ["glb"]

        # Two managed objects published via stage-then-copy.
        pubs = ctx.s3.published
        assert len(pubs) == 2
        by_name = {p["name"]: p for p in pubs}
        assert by_name["model.glb"]["content_type"] == "model/gltf-binary"
        assert by_name["model.glb"]["body"] == b"GLBBYTES"
        assert by_name["thumbnail.webp"]["content_type"] == "image/webp"
        assert all(p["instance_id"] == "n_mdl0001" for p in pubs)
        assert all(
            p["destination_uri"].startswith(
                "s3://derived-bucket/tenant/t-1/assets/asset-123/representations/"
            )
            for p in pubs
        )
        # No raw writes — the raw client is for reads only.
        assert ctx.s3.client.put_calls == []

        # Output carries ready-to-register managed components.
        assert out.data["asset_id"] == "asset-123"
        model = out.data["model"]
        thumb = out.data["thumbnail"]
        assert model["origin"] == "managed"
        assert model["components"][0]["kind"] == "model"
        assert model["components"][0]["format"] == "glb"
        assert model["technical"]["mediaType"] == "model"
        assert model["technical"]["source_format"] == "obj"
        assert thumb["components"][0]["format"] == "webp"
        assert thumb["technical"]["width"] == 256

        # technical.model facts, measured on the same loaded scene (no second read).
        assert out.data["technical_metadata"] == {
            "sourceFormat": "obj",
            "meshCount": 1,
            "vertexCount": 3,
            "triangleCount": 1,
            "materialCount": 0,
            "textureCount": 0,
            "isWatertight": False,
        }

    def test_asset_id_from_ingest_detail(self, fake_trimesh):
        ctx = _ctx({})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-from-detail", "uri": "s3://src/m.glb"}}),
        )
        assert out.data["asset_id"] == "a-from-detail"

    def test_missing_asset_id_raises(self):
        """No asset id from config, the payload, OR the run's subject.

        The subject is now a legitimate source of the id — that is what makes the
        declared ``consumes.subject`` contract usable past the first hop — so this
        must clear it to exercise the genuine "no asset anywhere" refusal.
        """
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(ValueError, match="asset_id"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))


# ---------------------------------------------------------------------------
# Software rasterizer (real numpy/Pillow — skipped when unavailable)
# ---------------------------------------------------------------------------


class TestRenderThumbnail:
    def test_renders_tetrahedron_to_square_image(self):
        np = pytest.importorskip("numpy")
        pytest.importorskip("PIL")
        from render import render_thumbnail

        vertices = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.5, 1.0, 0.0], [0.5, 0.5, 1.0]])
        faces = np.array([[0, 1, 2], [0, 1, 3], [1, 2, 3], [0, 2, 3]])
        image = render_thumbnail(vertices, faces, dimension=64)

        assert image.size == (64, 64)
        assert image.mode == "RGB"
        # The mesh must actually be drawn: some pixels differ from the background.
        colors = {c for _count, c in image.getcolors(maxcolors=65536)}
        assert len(colors) > 1

    def test_empty_mesh_raises(self):
        np = pytest.importorskip("numpy")
        pytest.importorskip("PIL")
        from render import render_thumbnail

        with pytest.raises(ValueError, match="no renderable geometry"):
            render_thumbnail(np.zeros((0, 3)), np.zeros((0, 3)), dimension=64)

    def test_dense_subject_dominates_framing_over_sparse_backdrop(self):
        """Regression (bugatti.obj): a huge low-poly backdrop plane must not
        shrink the dense subject to a speck — framing follows vertex mass."""
        np = pytest.importorskip("numpy")
        pytest.importorskip("PIL")
        from render import core_bounds

        rng = np.random.default_rng(42)
        # Dense subject: 10k vertices inside a unit box at the origin.
        subject = rng.uniform(-0.5, 0.5, size=(10_000, 3))
        # Sparse backdrop: 8 vertices spanning a 100x-larger box.
        backdrop = np.array(
            [
                [-50.0, -1.0, -50.0],
                [50.0, -1.0, -50.0],
                [-50.0, -1.0, 50.0],
                [50.0, -1.0, 50.0],
                [-50.0, 30.0, -50.0],
                [50.0, 30.0, -50.0],
                [-50.0, 30.0, 50.0],
                [50.0, 30.0, 50.0],
            ]
        )
        vertices = np.vstack([subject, backdrop])

        lo, hi = core_bounds(np, vertices)
        extent = float((hi - lo).max())
        # The core extent tracks the subject (~1.0), not the backdrop (100).
        assert extent < 2.0


# ---------------------------------------------------------------------------
# The rendered still is lossless by default
# ---------------------------------------------------------------------------


class TestThumbnailLossless:
    """This node's still IS the thumbnail — there is no separate proxy to trade
    against — and it is a flat-shaded synthetic render, which is close to the worst
    case for a lossy quantiser (banding across the flat faces, ringing along the
    silhouette) and a good case for lossless WebP. The fake records the kwarg.
    """

    def test_requests_a_lossless_render_by_default(self, fake_trimesh):
        ctx = _ctx({"asset_id": "asset-123"})
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert fake_trimesh.captured_encode["lossless"] is True

    def test_an_explicit_false_is_honoured(self, fake_trimesh):
        """`config.get(...) or True` would swallow this."""
        ctx = _ctx({"asset_id": "asset-123", "thumbnail_lossless": False})
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert fake_trimesh.captured_encode["lossless"] is False

    def test_the_default_constant_is_lossless(self):
        assert h.DEFAULT_THUMBNAIL_LOSSLESS is True


# ---------------------------------------------------------------------------
# Thumbnail color (real numpy/Pillow/trimesh — skipped when unavailable)
# ---------------------------------------------------------------------------


def _cube():
    """Unit-cube (vertices, faces) as plain nested lists."""
    vertices = [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [1.0, 1.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
        [1.0, 0.0, 1.0],
        [1.0, 1.0, 1.0],
        [0.0, 1.0, 1.0],
    ]
    # fmt: off
    faces = [
        [0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6],
        [1, 2, 6], [1, 6, 5], [0, 3, 7], [0, 7, 4],
    ]
    # fmt: on
    return vertices, faces


class TestThumbnailColor:
    """The thumbnail must carry the model's colors, not one hardcoded tint."""

    def test_face_colors_drive_the_rendered_pixels(self):
        np = pytest.importorskip("numpy")
        pytest.importorskip("PIL")
        from render import render_thumbnail

        vertices, faces = _cube()
        red = np.tile(np.array([220, 20, 20], dtype=np.uint8), (len(faces), 1))
        image = render_thumbnail(vertices, faces, dimension=64, face_colors=red)

        pixels = [c for _n, c in image.getcolors(maxcolors=65536) if c != (244, 246, 248)]
        assert pixels, "mesh was not drawn"
        # Every drawn pixel is a shaded red, never the steel-blue fallback.
        assert all(r > g and r > b for r, g, b in pixels)

    def test_falls_back_to_base_color_without_face_colors(self):
        pytest.importorskip("numpy")
        pytest.importorskip("PIL")
        from render import BASE_COLOR, render_thumbnail

        vertices, faces = _cube()
        image = render_thumbnail(vertices, faces, dimension=64)

        pixels = [c for _n, c in image.getcolors(maxcolors=65536) if c != (244, 246, 248)]
        assert pixels
        # Fallback tint is blue-dominant (steel blue), matching BASE_COLOR.
        assert BASE_COLOR[2] > BASE_COLOR[0]
        assert all(b > r for r, _g, b in pixels)

    def test_mismatched_face_colors_are_ignored_not_fatal(self):
        np = pytest.importorskip("numpy")
        pytest.importorskip("PIL")
        from render import render_thumbnail

        vertices, faces = _cube()
        image = render_thumbnail(
            vertices,
            faces,
            dimension=32,
            face_colors=np.zeros((3, 3), dtype=np.uint8),  # wrong length
        )
        assert image.size == (32, 32)


class TestSceneGeometryColors:
    """_scene_geometry must lift per-mesh material colors out of the scene."""

    @staticmethod
    def _scene_with_material_colors():
        trimesh = pytest.importorskip("trimesh")
        from trimesh.visual import TextureVisuals
        from trimesh.visual.material import PBRMaterial

        subject = trimesh.creation.box(extents=(1.0, 1.0, 1.0))
        subject.visual = TextureVisuals(material=PBRMaterial(baseColorFactor=[255, 0, 0, 255]))
        rig = trimesh.creation.box(extents=(1.0, 1.0, 1.0))
        rig.apply_translation((4.0, 0.0, 0.0))
        rig.visual = TextureVisuals(material=PBRMaterial(baseColorFactor=[255, 255, 255, 255]))
        return trimesh, trimesh.Scene({"subject": subject, f"{h.RIG_MARKER}softbox": rig})

    def test_material_base_color_becomes_per_face_albedo(self):
        np = pytest.importorskip("numpy")
        trimesh, scene = self._scene_with_material_colors()
        reloaded = h._load_scene(trimesh, scene.export(file_type="glb"), "glb")

        _vertices, faces, face_colors = h._scene_geometry(reloaded)

        assert face_colors is not None
        assert len(face_colors) == len(faces)
        colors = np.asarray(face_colors)
        # Red material → red-dominant albedo on every face.
        assert (colors[:, 0] > colors[:, 1]).all()
        assert (colors[:, 0] > colors[:, 2]).all()

    def test_studio_rig_geometry_is_excluded_from_the_render(self):
        pytest.importorskip("numpy")
        trimesh, scene = self._scene_with_material_colors()
        reloaded = h._load_scene(trimesh, scene.export(file_type="glb"), "glb")

        vertices, faces, _colors = h._scene_geometry(reloaded)

        # Only the subject cube survives (the __mlrig__ softbox is dropped).
        assert len(vertices) == len(trimesh.creation.box().vertices)
        assert len(faces) == len(trimesh.creation.box().faces)

    def test_vertex_colors_are_averaged_per_face(self):
        np = pytest.importorskip("numpy")
        trimesh = pytest.importorskip("trimesh")

        mesh = trimesh.creation.box()
        mesh.visual.vertex_colors = np.tile([10, 200, 30, 255], (len(mesh.vertices), 1))
        _v, faces, face_colors = h._scene_geometry(trimesh.Scene({"mesh": mesh}))

        assert face_colors is not None
        colors = np.asarray(face_colors)
        assert len(colors) == len(faces)
        assert (colors[:, 1] > colors[:, 0]).all()  # green-dominant

    def test_uncolored_scene_reports_no_face_colors(self):
        pytest.importorskip("numpy")
        trimesh = pytest.importorskip("trimesh")

        mesh = trimesh.creation.box()
        _v, _f, face_colors = h._scene_geometry(trimesh.Scene({"mesh": mesh}))

        # No materials/vertex colors → let the rasterizer use its fallback.
        assert face_colors is None

    def test_base_color_texture_is_sampled_at_the_uvs(self):
        """Regression: trimesh leaves PBRMaterial.image unset for glTF, so the
        texture must be resolved via to_color(), not by probing material.image —
        otherwise textured meshes silently fell back to a flat gray factor."""
        np = pytest.importorskip("numpy")
        trimesh = pytest.importorskip("trimesh")
        PIL_Image = pytest.importorskip("PIL.Image")
        from trimesh.visual import TextureVisuals

        mesh = trimesh.creation.box()
        mesh.visual = TextureVisuals(
            uv=np.full((len(mesh.vertices), 2), 0.5),
            image=PIL_Image.new("RGB", (4, 4), (20, 120, 220)),
        )
        scene = trimesh.Scene({"plate": mesh})
        reloaded = h._load_scene(trimesh, scene.export(file_type="glb"), "glb")

        _v, _f, face_colors = h._scene_geometry(reloaded)

        assert face_colors is not None
        colors = np.asarray(face_colors)
        # Texture blue, not trimesh's default gray factor (102/102/102).
        assert (colors[:, 2] > colors[:, 0] + 50).all()

    def test_handler_publishes_a_colored_thumbnail_end_to_end(self, monkeypatch):
        """The colors must survive the whole node, not just the helpers: a red
        GLB in, a red-dominant WebP out (previously always steel blue)."""
        pytest.importorskip("numpy")
        trimesh = pytest.importorskip("trimesh")
        PIL_Image = pytest.importorskip("PIL.Image")
        from trimesh.visual import TextureVisuals
        from trimesh.visual.material import PBRMaterial

        mesh = trimesh.creation.box()
        mesh.visual = TextureVisuals(material=PBRMaterial(baseColorFactor=[1.0, 0.0, 0.0, 1.0]))
        glb = trimesh.Scene({"body": mesh}).export(file_type="glb")

        monkeypatch.setattr(h, "_load_trimesh", lambda: trimesh)
        ctx = _ctx(
            {"asset_id": "a-1", "thumbnail_dimension": 96},
            subject_uri="s3://src/model.glb",
        )
        monkeypatch.setattr(
            ctx.s3.client,
            "get_object",
            lambda Bucket, Key: {"Body": io.BytesIO(glb)},  # noqa: N803
        )

        h.handler.__wrapped__(ctx, NodeInput(data={}))

        thumb = next(p for p in ctx.s3.published if p["name"] == "thumbnail.webp")
        image = PIL_Image.open(io.BytesIO(thumb["body"])).convert("RGB")
        drawn = [c for _n, c in image.getcolors(maxcolors=1 << 20) if c != (244, 246, 248)]
        assert drawn
        assert sum(1 for r, g, b in drawn if r > g + 30 and r > b + 30) > len(drawn) / 2


# ---------------------------------------------------------------------------
# Multi-file sources: OBJ + sibling MTL (+ textures)
# ---------------------------------------------------------------------------

_OBJ = """mtllib cube.mtl
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
usemtl red
f 1 2 3
f 1 3 4
"""

_MTL = "newmtl red\nKd 0.85 0.10 0.08\n"

_TEXTURED_OBJ = """mtllib painted.mtl
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
vt 0 0
vt 1 0
vt 1 1
vt 0 1
usemtl painted
f 1/1 2/2 3/3
f 1/1 3/3 4/4
"""

# White base color + a texture: the texture is the only real color signal.
_TEXTURED_MTL = "newmtl painted\nKd 1.0 1.0 1.0\nmap_Kd ..\\textures\\body.png\n"


class _SiblingS3Client:
    """Serves the source object plus its sidecars, recording every read."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.gets: list[str] = []
        self.put_calls: list[dict] = []

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        self.gets.append(Key)
        if Key not in self.objects:
            raise KeyError(f"NoSuchKey: {Key}")
        body = self.objects[Key]
        return {"Body": io.BytesIO(body), "ContentLength": len(body)}


class TestObjSidecarMaterials:
    """An OBJ keeps its colors in a sibling .mtl — it must be fetched."""

    PREFIX = "tenants/t-1/assets/a-1"

    def _run(self, monkeypatch, objects: dict[str, bytes]):
        trimesh = pytest.importorskip("trimesh")
        pytest.importorskip("numpy")
        pytest.importorskip("PIL")

        monkeypatch.setattr(h, "_load_trimesh", lambda: trimesh)
        ctx = _ctx(
            {"asset_id": "a-1", "thumbnail_dimension": 64},
            subject_uri=f"s3://src-bucket/{self.PREFIX}/model.obj",
        )
        client = _SiblingS3Client(objects)
        monkeypatch.setattr(ctx.s3, "client", client)
        captured: dict = {}

        def _capture(vertices, faces, *, dimension, quality, lossless=None, face_colors=None):
            captured["face_colors"] = face_colors
            return b"WEBP"

        monkeypatch.setattr(h, "_render_thumbnail_webp", _capture)
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        return captured["face_colors"], client

    def test_sibling_mtl_supplies_the_thumbnail_colors(self, monkeypatch):
        np = pytest.importorskip("numpy")
        face_colors, client = self._run(
            monkeypatch,
            {
                f"{self.PREFIX}/model.obj": _OBJ.encode(),
                f"{self.PREFIX}/cube.mtl": _MTL.encode(),
            },
        )

        assert f"{self.PREFIX}/cube.mtl" in client.gets
        assert face_colors is not None
        colors = np.asarray(face_colors)
        # Kd 0.85/0.10/0.08 → red-dominant, not the steel-blue fallback.
        assert (colors[:, 0] > colors[:, 1] + 50).all()

    def test_missing_mtl_falls_back_to_todays_behavior(self, monkeypatch):
        face_colors, client = self._run(monkeypatch, {f"{self.PREFIX}/model.obj": _OBJ.encode()})

        # The lookup was attempted and failed; the node still succeeded with an
        # uncolored render instead of erroring out.
        assert f"{self.PREFIX}/cube.mtl" in client.gets
        assert face_colors is None

    def test_texture_sidecar_is_found_by_basename_and_drives_the_color(self, monkeypatch):
        """The MTL points at ..\\textures\\body.png (an authored path that escapes
        the prefix); the file itself sits next to the model."""
        np = pytest.importorskip("numpy")
        PIL_Image = pytest.importorskip("PIL.Image")

        buf = io.BytesIO()
        PIL_Image.new("RGB", (8, 8), (30, 90, 220)).save(buf, format="PNG")
        face_colors, client = self._run(
            monkeypatch,
            {
                f"{self.PREFIX}/model.obj": _TEXTURED_OBJ.encode(),
                f"{self.PREFIX}/painted.mtl": _TEXTURED_MTL.encode(),
                f"{self.PREFIX}/body.png": buf.getvalue(),
            },
        )

        assert f"{self.PREFIX}/body.png" in client.gets
        # Nothing outside the asset prefix was ever read.
        assert all(key.startswith(f"{self.PREFIX}/") for key in client.gets)
        assert face_colors is not None
        colors = np.asarray(face_colors)
        # Texture blue wins over the material's white Kd.
        assert (colors[:, 2] > colors[:, 0] + 50).all()

    def test_node_still_works_when_no_resolver_is_available(self, monkeypatch):
        """Sidecar resolution is best-effort: with no resolver the node must still
        convert the geometry (the pre-existing behavior)."""
        trimesh = pytest.importorskip("trimesh")
        pytest.importorskip("numpy")
        pytest.importorskip("PIL")

        monkeypatch.setattr(h, "_load_trimesh", lambda: trimesh)
        monkeypatch.setattr(h, "_build_resolver", lambda ctx, bucket, key, log: None)
        ctx = _ctx(
            {"asset_id": "a-1", "thumbnail_dimension": 64},
            subject_uri=f"s3://src-bucket/{self.PREFIX}/model.obj",
        )
        client = _SiblingS3Client({f"{self.PREFIX}/model.obj": _OBJ.encode()})
        monkeypatch.setattr(ctx.s3, "client", client)

        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        assert out.data["asset_id"] == "a-1"
        assert any(p["name"] == "thumbnail.webp" for p in ctx.s3.published)
        # No sidecar lookups happened — only the source object was read.
        assert client.gets == [f"{self.PREFIX}/model.obj"]

    def test_build_resolver_never_raises(self):
        """A resolver construction problem must not become a conversion error."""

        class _Boom:
            @property
            def client(self):
                raise RuntimeError("no client")

        assert h._build_resolver(_Boom(), "bucket", "key.obj", logging.getLogger("test")) is None


# ---------------------------------------------------------------------------
# Plain glTF + external .bin buffers
# ---------------------------------------------------------------------------


def _gltf_with_external_buffers() -> dict[str, bytes]:
    """A real multi-file glTF: ``model.gltf`` plus its ``gltf_buffer_*.bin``.

    Produced by trimesh's own exporter so the fixture matches what authoring
    tools actually emit (geometry in external buffers, nothing embedded).
    """
    trimesh = pytest.importorskip("trimesh")
    from trimesh.exchange.gltf import export_gltf

    return dict(export_gltf(trimesh.Scene(trimesh.creation.box())))


class TestExternalGltfRefDetection:
    """``_external_gltf_refs`` must name exactly the files that need fetching."""

    def test_external_buffer_and_image_uris_are_reported_in_order(self):
        doc = json.dumps(
            {
                "buffers": [{"uri": "b0.bin"}, {"uri": "b1.bin"}],
                "images": [{"uri": "tex.png"}],
            }
        ).encode()

        assert h._external_gltf_refs(doc) == ["b0.bin", "b1.bin", "tex.png"]

    def test_embedded_and_absent_uris_are_not_external(self):
        """A data: URI carries its own bytes; a bufferView-backed image and a
        GLB-chunk buffer have no ``uri`` at all. None of them need a sidecar."""
        doc = json.dumps(
            {
                "buffers": [{"uri": "data:application/octet-stream;base64,AAAA"}, {}],
                "images": [{"uri": None}, {"bufferView": 0}, {"uri": "   "}],
            }
        ).encode()

        assert h._external_gltf_refs(doc) == []

    def test_unparseable_document_reports_no_refs(self):
        """Malformed glTF is trimesh's error to raise, not a sidecar problem."""
        assert h._external_gltf_refs(b"\x00\x01not json") == []
        assert h._external_gltf_refs(b"[1, 2, 3]") == []

    def test_a_real_trimesh_gltf_export_is_recognised_as_multi_file(self):
        files = _gltf_with_external_buffers()
        bins = sorted(name for name in files if name.endswith(".bin"))

        assert bins, "fixture should have external buffers"
        assert sorted(h._external_gltf_refs(files["model.gltf"])) == bins


class TestExternalGltfBuffers:
    """A plain .gltf keeps its geometry in sibling .bin buffers.

    Regression cover for the prod failure: with no resolver trimesh indexed
    ``None`` inside ``_uri_to_bytes`` and the step died with
    ``TypeError: 'NoneType' object is not subscriptable``.
    """

    PREFIX = "tenants/t-1/assets/a-1"

    def _run(self, monkeypatch, objects, *, resolver=..., filename="model.gltf"):
        trimesh = pytest.importorskip("trimesh")
        pytest.importorskip("numpy")
        pytest.importorskip("PIL")

        monkeypatch.setattr(h, "_load_trimesh", lambda: trimesh)
        if resolver is not ...:
            monkeypatch.setattr(h, "_build_resolver", lambda *a, **k: resolver)
        ctx = _ctx(
            {"asset_id": "a-1", "thumbnail_dimension": 64},
            subject_uri=f"s3://src-bucket/{self.PREFIX}/{filename}",
        )
        client = _SiblingS3Client(objects)
        monkeypatch.setattr(ctx.s3, "client", client)
        monkeypatch.setattr(h, "_render_thumbnail_webp", lambda *a, **k: b"WEBP")
        return h.handler.__wrapped__(ctx, NodeInput(data={})), client, ctx

    def test_sibling_bin_buffers_are_fetched_and_the_glb_is_published(self, monkeypatch):
        files = _gltf_with_external_buffers()
        objects = {f"{self.PREFIX}/{name}": data for name, data in files.items()}

        out, client, ctx = self._run(monkeypatch, objects)

        assert out.data["asset_id"] == "a-1"
        by_name = {p["name"]: p for p in ctx.s3.published}
        assert by_name["model.glb"]["content_type"] == "model/gltf-binary"
        # A real GLB was produced from buffers that only S3 could supply.
        assert by_name["model.glb"]["body"][:4] == b"glTF"
        # Every external buffer was read from the model's own prefix.
        for name in files:
            if name.endswith(".bin"):
                assert f"{self.PREFIX}/{name}" in client.gets
        assert all(key.startswith(f"{self.PREFIX}/") for key in client.gets)

    def test_no_resolver_raises_a_named_sidecar_error_not_a_typeerror(self, monkeypatch):
        files = _gltf_with_external_buffers()
        objects = {f"{self.PREFIX}/{name}": data for name, data in files.items()}

        with pytest.raises(h.MissingSidecarError) as excinfo:
            self._run(monkeypatch, objects, resolver=None)

        message = str(excinfo.value)
        assert "gltf_buffer_0.bin" in message
        assert ".glb" in message, "the message should point at the self-contained option"

    def test_missing_buffers_raise_a_named_sidecar_error(self, monkeypatch):
        """The resolver exists but the .bin files were never uploaded."""
        files = _gltf_with_external_buffers()
        objects = {f"{self.PREFIX}/model.gltf": files["model.gltf"]}

        with pytest.raises(h.MissingSidecarError) as excinfo:
            self._run(monkeypatch, objects)

        assert "gltf_buffer_0.bin" in str(excinfo.value)

    def test_a_self_contained_glb_still_loads_without_a_resolver(self, monkeypatch):
        """The guard must fire only for genuinely external references."""
        trimesh = pytest.importorskip("trimesh")
        glb = trimesh.Scene(trimesh.creation.box()).export(file_type="glb")

        out, client, _ctx_ = self._run(
            monkeypatch,
            {f"{self.PREFIX}/model.glb": bytes(glb)},
            resolver=None,
            filename="model.glb",
        )

        assert out.data["asset_id"] == "a-1"
        assert client.gets == [f"{self.PREFIX}/model.glb"]

    def test_load_scene_passes_the_resolver_through_for_a_plain_gltf(self):
        """Guard placement check: a resolver-bearing call is never intercepted."""
        fake = _FakeTrimesh()
        doc = json.dumps({"buffers": [{"uri": "b0.bin"}]}).encode()
        sentinel = object()

        h._load_scene(fake, doc, "gltf", sentinel)

        assert fake.load_calls == [
            {"file_type": "gltf", "force": "scene", "process": False, "has_resolver": True}
        ]


# ---------------------------------------------------------------------------------------
# model_stats — the technical.model value
# ---------------------------------------------------------------------------------------


class _StatMesh:
    """Duck-typed trimesh geometry: what model_stats reads and nothing else."""

    def __init__(self, n_vertices: int, n_faces: int, *, watertight=True, material=None):
        self.vertices = [[float(i), 0.0, 0.0] for i in range(n_vertices)]
        self.faces = [[0, 1, 2] for _ in range(n_faces)]
        self.is_watertight = watertight
        self.visual = SimpleNamespace(material=material) if material is not None else None


class _StatGraph:
    def __init__(self, placements: dict[str, str]) -> None:
        self._placements = placements  # node -> geometry name
        self.nodes_geometry = list(placements)

    def __getitem__(self, node: str):
        return None, self._placements[node]


class _StatScene:
    def __init__(self, geometry, placements=None, *, extents=(2.0, 1.0, 0.5), units=None):
        self.geometry = geometry
        self.graph = _StatGraph(placements) if placements else None
        self.extents = extents
        self.units = units


class TestModelStats:
    def test_counts_are_per_rendered_instance(self):
        """A mesh placed twice is drawn twice; the counts describe what the viewer draws."""
        box = _StatMesh(8, 12)
        scene = _StatScene({"box": box}, {"a": "box", "b": "box"})
        stats = h.model_stats(scene, "glb")
        assert (stats["meshCount"], stats["vertexCount"], stats["triangleCount"]) == (2, 16, 24)

    def test_materials_and_textures_are_distinct_objects(self):
        textured = SimpleNamespace(image=object())
        plain = SimpleNamespace(image=None, baseColorTexture=None)
        scene = _StatScene(
            {
                "a": _StatMesh(3, 1, material=textured),
                "b": _StatMesh(3, 1, material=textured),  # shared material, one texture
                "c": _StatMesh(3, 1, material=plain),
                "d": _StatMesh(3, 1),  # vertex colours only: no material
            }
        )
        stats = h.model_stats(scene, "obj")
        assert stats["materialCount"] == 2
        assert stats["textureCount"] == 1

    def test_a_flat_colour_swatch_is_not_a_texture(self):
        """trimesh gives a colour-only material a uniform 2x2 image; that is not a texture."""

        class _Img:
            def __init__(self, size, pixels):
                self.size, self._pixels = size, pixels

            def getdata(self):
                return self._pixels

        swatch = SimpleNamespace(image=_Img((2, 2), [(213, 114, 43, 255)] * 4))
        tiny_real = SimpleNamespace(image=_Img((2, 2), [(0, 0, 0, 255), (255, 255, 255, 255)] * 2))
        real = SimpleNamespace(image=_Img((512, 512), [(1, 2, 3)]))
        scene = _StatScene(
            {
                "a": _StatMesh(3, 1, material=swatch),
                "b": _StatMesh(3, 1, material=tiny_real),
                "c": _StatMesh(3, 1, material=real),
            }
        )
        stats = h.model_stats(scene, "obj")
        assert stats["materialCount"] == 3
        assert stats["textureCount"] == 2

    def test_bounds_come_from_the_scene_extents(self):
        stats = h.model_stats(_StatScene({"m": _StatMesh(3, 1)}, extents=(10, 2.5, 0.125)), "stl")
        assert (stats["boundsX"], stats["boundsY"], stats["boundsZ"]) == (10.0, 2.5, 0.125)

    def test_units_only_when_the_file_declares_them(self):
        assert "units" not in h.model_stats(_StatScene({"m": _StatMesh(3, 1)}), "glb")
        declared = h.model_stats(_StatScene({"m": _StatMesh(3, 1)}, units="meters"), "glb")
        assert declared["units"] == "meters"

    def test_watertight_needs_every_geometry_closed(self):
        closed = _StatScene({"a": _StatMesh(8, 12), "b": _StatMesh(8, 12)})
        opened = _StatScene({"a": _StatMesh(8, 12), "b": _StatMesh(3, 1, watertight=False)})
        assert h.model_stats(closed, "stl")["isWatertight"] is True
        assert h.model_stats(opened, "stl")["isWatertight"] is False

    def test_a_bare_mesh_is_one_mesh(self):
        """Single-mesh formats load as a Trimesh, not a Scene."""
        single = _StatMesh(4, 2)
        single.extents = (1, 1, 1)
        stats = h.model_stats(single, "STL")
        assert stats["meshCount"] == 1
        assert stats["sourceFormat"] == "stl"
        assert stats["vertexCount"] == 4

    def test_field_names_are_the_catalog_blocks(self):
        """The dict is written as-is into technical.model: every key must be a block field."""
        stats = h.model_stats(_StatScene({"m": _StatMesh(3, 1)}, units="mm"), "glb")
        declared = {
            "sourceFormat",
            "meshCount",
            "vertexCount",
            "triangleCount",
            "materialCount",
            "textureCount",
            "boundsX",
            "boundsY",
            "boundsZ",
            "units",
            "isWatertight",
        }
        assert set(stats) <= declared
        assert set(stats) == declared  # all present for a scene that declares everything

    def test_a_converting_chain_can_name_the_original_format(self, fake_trimesh):
        ctx = _ctx(
            {"asset_id": "asset-123", "source_format": "blend"},
            subject_uri="s3://src/converted.glb",
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert out.data["technical_metadata"]["sourceFormat"] == "blend"

    def test_a_stats_failure_never_costs_the_proxy(self, fake_trimesh, monkeypatch):
        monkeypatch.setattr(h, "model_stats", lambda *_: (_ for _ in ()).throw(RuntimeError("x")))
        ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/original.obj")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert out.data["model"]["components"][0]["format"] == "glb"
        assert out.data["technical_metadata"] == {"sourceFormat": "obj"}


class TestWelding:
    def test_vertices_and_watertightness_are_measured_welded(self):
        """An STL arrives as a triangle soup; the facts describe the welded shape."""

        class _Soup(_StatMesh):
            def copy(self):
                return _Soup(len(self.vertices), len(self.faces), watertight=self.is_watertight)

            def merge_vertices(self, **_kw):
                # A closed tetrahedron: 4 triangles, 12 soup vertices -> 4 welded, closed.
                self.vertices = self.vertices[:4]
                self.is_watertight = True

        soup = _Soup(12, 4, watertight=False)
        stats = h.model_stats(_StatScene({"part": soup}), "stl")
        assert stats["vertexCount"] == 4
        assert stats["triangleCount"] == 4
        assert stats["isWatertight"] is True
        # The source geometry itself is untouched: the proxy is exported from it.
        assert len(soup.vertices) == 12


# ---------------------------------------------------------------------------
# Output contract — the declared output_schema is what the handler returns
# ---------------------------------------------------------------------------
#
# G15 resolves every shipped {{nodes.<alias>.output.<path>}} reference against this
# version's output_schema, and the canvas picker offers exactly those paths. These run
# the real handler and hold the declaration to what it returns, both ways.

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

#: The scene-dependent facts. The fake scene declares no units and has no measurable
#: extent, and the block's own contract is "absent when the file declares none".
_SCENE_DEPENDENT = {
    "technical_metadata.boundsX",
    "technical_metadata.boundsY",
    "technical_metadata.boundsZ",
    "technical_metadata.units",
}
#: Everything `model_stats` computes; only `sourceFormat` survives a stats failure.
_STATS = {
    "technical_metadata.meshCount",
    "technical_metadata.vertexCount",
    "technical_metadata.triangleCount",
    "technical_metadata.materialCount",
    "technical_metadata.textureCount",
    "technical_metadata.isWatertight",
} | _SCENE_DEPENDENT


class TestOutputContract:
    def test_a_converted_model(self, fake_trimesh):
        ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/original.obj")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=_SCENE_DEPENDENT, label="converted"
        )

    def test_a_stats_failure_still_matches(self, fake_trimesh, monkeypatch):
        monkeypatch.setattr(h, "model_stats", lambda *_: (_ for _ in ()).throw(RuntimeError("x")))
        ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/original.obj")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert_output_matches_manifest(out.data, _MANIFEST, absent_ok=_STATS, label="no stats")
