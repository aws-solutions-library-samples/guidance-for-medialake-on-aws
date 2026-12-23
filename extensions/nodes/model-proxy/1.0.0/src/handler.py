"""3D model proxy pipeline node (trimesh — GLB normalize + thumbnail).

Loads a source 3D model (OBJ, glTF, GLB, PLY, STL, OFF — the trimesh-supported
set) and produces two standardized renditions:

* **model** — the scene normalized/re-exported as **GLB** (binary glTF 2.0),
  the web-native delivery format for <model-viewer> / three.js.
* **thumbnail** — a square WebP render (flat-shaded software rasterizer, no
  GPU/GL required) for search cards. Per-face albedo is taken from the source
  materials (vertex colors, base-color texture, or ``baseColorFactor``) so the
  card carries the model's real colors like the asset-detail viewer, and
  studio-scaffolding geometry tagged by ``blend-to-glb`` is skipped.

Both are written to the managed **Derived bucket** with tenant-scoped,
identity-addressed keys (mirroring ``image-proxy``) and emitted as
ready-to-register managed components under ``output.model`` /
``output.thumbnail`` for the downstream ``representation-register`` (derive)
nodes.

Unsupported authoring formats (FBX, USD/USDZ, BLEND) fail with a clear error —
they need proprietary SDKs or a full DCC to convert faithfully.

Multi-file sources are supported: an OBJ's ``mtllib``/texture references and a
plain glTF's external buffers/images are resolved from the source object's own
S3 prefix via :mod:`s3_resolver`. Anything unresolvable is skipped, so such a
model still converts — just without the missing material.

trimesh/numpy/Pillow are provided by the container image; they are imported
lazily via :func:`_load_trimesh` / the render module so unit tests can inject
fakes without the native deps present.
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
import uuid
from collections.abc import Iterator
from typing import Any

# Add src to path for sibling module imports (render.py).
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside the container image
# (unit tests / local runs). In the built container the middleware is COPYed to
# the task root, so this fallback is a no-op there.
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
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.locations import derived_location  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = [
    "handler",
    "MissingSidecarError",
    "MissingSourceError",
    "UnsupportedModelFormatError",
    "resolve_source_uri",
]

logger = logging.getLogger(__name__)

DEFAULT_THUMB_DIM = 512
DEFAULT_QUALITY = 82

#: Studio-scaffolding marker applied by ``blend-to-glb``'s exporter (light rigs,
#: backdrops). Objects carrying it survive the glTF export + this node's
#: normalization, so the thumbnail render skips them exactly like the frontend
#: viewer does.
RIG_MARKER = "__mlrig__"

#: The rendered still is encoded LOSSLESSLY.
#:
#: This node's still IS the thumbnail — there is no separate viewing proxy for it to
#: trade against — and it is a synthetic render of flat-shaded geometry: large areas
#: of near-flat colour with hard silhouette edges. That is close to the worst case
#: for a lossy quantiser (banding across the gradients, ringing along the edges) and
#: close to the best case for lossless WebP, which compresses flat regions well. So
#: lossless here costs less than it would on a photograph and removes artefacts that
#: would otherwise be mistaken for faceting in the model.
#:
#: This makes the ENCODE lossless; the fixed 512 px raster size is a separate choice.
DEFAULT_THUMBNAIL_LOSSLESS = True

#: Pillow WebP ``method`` (0-6) — compression effort, not fidelity. Note that under
#: ``lossless=True`` Pillow's ``quality`` argument also means effort, so passing the
#: lossy default there would ask for a cheaper search rather than a better image.
_LOSSLESS_METHOD = 6

# Formats trimesh loads reliably without proprietary SDKs.
SUPPORTED_EXTENSIONS = {"obj", "gltf", "glb", "ply", "stl", "off"}
# Recognized-but-unconvertible authoring formats (clear error instead of a
# cryptic trimesh loader failure).
UNSUPPORTED_EXTENSIONS = {"fbx", "usd", "usda", "usdc", "usdz", "blend", "ma", "mb", "max", "c4d", "dae", "3mf"}


class MissingSourceError(ValueError):
    """Raised when no source model URI can be resolved."""


class UnsupportedModelFormatError(ValueError):
    """Raised for authoring formats that cannot be converted without a DCC/SDK."""


class MissingSidecarError(ValueError):
    """Raised when a non-self-contained source cannot reach its required sidecars.

    A plain ``.gltf`` keeps its geometry in external ``.bin`` buffers. Without
    them there is nothing to convert, so this is a hard failure — but it must be
    reported as an actionable message ("upload the buffers next to the .gltf")
    rather than the raw ``TypeError`` trimesh raises when handed no resolver.
    """


# ---------------------------------------------------------------------------
# trimesh loader (indirected for testability)
# ---------------------------------------------------------------------------


def _load_trimesh() -> Any:
    """Import and return the ``trimesh`` module.

    Isolated in a function so unit tests can monkeypatch it with a fake and run
    without the native dependency stack installed.
    """
    import trimesh  # noqa: PLC0415

    return trimesh


def _render_thumbnail_webp(
    vertices: Any,
    faces: Any,
    *,
    dimension: int,
    quality: int,
    lossless: bool = DEFAULT_THUMBNAIL_LOSSLESS,
    face_colors: Any = None,
) -> bytes:
    """Render the mesh to a square WebP via the software rasterizer."""
    from render import render_thumbnail  # noqa: PLC0415

    image = render_thumbnail(vertices, faces, dimension=dimension, face_colors=face_colors)
    buf = io.BytesIO()
    if lossless:
        image.save(buf, format="WEBP", lossless=True, method=_LOSSLESS_METHOD)
    else:
        image.save(buf, format="WEBP", quality=quality)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# S3 URI helpers + robust source resolution (parity with image-proxy)
# ---------------------------------------------------------------------------


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Parse ``s3://bucket/key`` into ``(bucket, key)``."""
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {s3_uri!r}")
    rest = s3_uri[len("s3://") :]
    if "/" not in rest:
        raise ValueError(f"Invalid S3 URI (no key): {s3_uri!r}")
    idx = rest.index("/")
    bucket, key = rest[:idx], rest[idx + 1 :]
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI (empty bucket or key): {s3_uri!r}")
    return bucket, key


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _subject_asset_id(ctx: NodeContext) -> str | None:
    """The run's subject asset id, as resolved by the middleware.

    Last resort behind config and payload, and it is what makes the declared
    ``consumes.subject`` contract usable past the first hop. The trigger worker's
    seeded input carries a flat ``assetId`` for ENTRY nodes, so a node wired
    DOWNSTREAM of another — whose output need not carry an asset id — was otherwise
    rejected for want of an id that was already on the context.

    Only a SINGLE subject is used. Several means the run fans out and this node
    cannot know which one it is for; the middleware already refuses that shape for a
    declaring node, so returning ``None`` here keeps the two consistent rather than
    silently picking the first.
    """
    subject = getattr(ctx, "subject", None)
    resolved = getattr(subject, "asset_id", None)
    if resolved:
        return str(resolved)
    ids = getattr(ctx, "subject_asset_ids", None) or []
    return str(ids[0]) if len(ids) == 1 else None


def resolve_asset_identity(data: dict[str, Any], ctx: NodeContext) -> tuple[str | None, str]:
    """Resolve ``(asset_id, tenant_id)`` from the upstream payload / context."""
    detail = _as_record(data.get("detail"))
    asset_id = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
        or _subject_asset_id(ctx)
        or None
    )
    tenant_id = detail.get("tenant_id") or data.get("tenant_id") or ctx.tenant_id or ""
    return asset_id, tenant_id


#: What this node reads, in preference order. Mirrored in the manifest as
#: ``consumes.accepts``: the middleware pre-resolves the run's subject from that,
#: and this constant drives the fallback resolve for an explicit config
#: ``asset_id`` that is not the run's subject.
SOURCE_ACCEPTS = ("source/original",)


def resolve_source_uri(
    config: dict[str, Any],
    data: dict[str, Any],
    asset_id: str | None,
    tenant_id: str,
    *,
    ctx: Any = None,
) -> str:
    """Resolve the source 3D model ``s3://`` URI.

    Priority:

    1. An explicit config ``source_uri`` — the author pointing at specific bytes,
       typically an execution-scoped intermediate an upstream node just wrote.
    2. The middleware-resolved SUBJECT (``ctx.subject``), selected by the Asset
       Service against this node's declared ``accepts``.
    3. A direct resolve for an explicit config ``asset_id`` that is not the run's
       subject.

    What is deliberately NOT here any more: reading a location off the upstream
    payload (``detail.uri`` / ``location.uri`` / ``s3_uri`` / ``bucket``+``key``).
    A URI on an event is a cached authorization and storage decision — it goes
    stale, it encodes a storage class that may since have become Glacier, and it is
    only present at all when the trigger happened to be an ingest. Two pipelines
    differing only in their trigger behaved differently for exactly that reason.
    The subject is a reference; the location is derived from it, here, now.
    """
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured

    subject = getattr(ctx, "subject", None)
    if subject is not None and getattr(subject, "asset_id", None) == asset_id:
        uri = subject.primary().uri
        if uri:
            return uri

    accessor = getattr(ctx, "assets", None)
    if accessor is not None and asset_id:
        resolved = accessor.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
        uri = resolved.primary().uri
        if uri:
            return uri

    raise MissingSourceError(
        f"Could not resolve source bytes for asset {asset_id!r} (tenant {tenant_id!r}). "
        f"The Asset Service has no representation matching {list(SOURCE_ACCEPTS)}, and no "
        "explicit 'source_uri' was configured. This node does NOT read a location off the "
        "upstream payload: a URI on an event is a cached authorization and storage decision "
        "that goes stale, and it is only present when the trigger happened to be an ingest "
        "— which is why two pipelines differing only in their trigger behaved differently. "
        "Register the source representation, or set 'source_uri' explicitly."
    )


def _derived_key(tenant_id: str, asset_id: str, representation_id: str, filename: str) -> str:
    """Tenant-first, identity-addressed Derived key (parity with ``image-proxy``)."""
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/v1/{filename}"


def _source_extension(key: str) -> str:
    filename = key.rsplit("/", 1)[-1]
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


# ---------------------------------------------------------------------------
# GLB normalization + mesh flattening
# ---------------------------------------------------------------------------


def _external_gltf_refs(data: bytes) -> list[str]:
    """Return the external file names a plain glTF depends on, in document order.

    Only ``buffers[]`` and ``images[]`` carry external references. An entry is
    external when its ``uri`` is a plain relative name — embedded ``data:`` URIs
    and entries with no ``uri`` at all (GLB-chunk buffers, ``bufferView``-backed
    images) need no sidecar and are excluded.

    A document that cannot be parsed yields ``[]``: that is trimesh's problem to
    report, not a sidecar problem.
    """
    try:
        doc = json.loads(data.decode("utf-8"))
    except Exception:  # noqa: BLE001 — malformed glTF: let trimesh report it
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


def _load_scene(trimesh_mod: Any, data: bytes, ext: str, resolver: Any = None) -> Any:
    """Load the source bytes into a trimesh Scene.

    ``resolver`` lets multi-file sources reach their sidecars (an OBJ's ``.mtl`` +
    textures, a plain glTF's buffers/images). For OBJ/PLY/STL/OFF it is genuinely
    optional — without it trimesh loads the geometry alone, which is the
    pre-existing behavior.

    A plain ``.gltf`` is different: its geometry lives in external ``.bin``
    buffers, so there is nothing to degrade to. trimesh does not check for a
    missing resolver either — ``_uri_to_bytes`` indexes it directly and dies with
    ``TypeError: 'NoneType' object is not subscriptable``. Both cases are
    converted here into :class:`MissingSidecarError`, which names the files that
    could not be read.
    """
    refs = _external_gltf_refs(data) if ext == "gltf" else []
    if refs and resolver is None:
        raise MissingSidecarError(
            f"glTF source references {len(refs)} external file(s) that cannot be "
            f"read because no sidecar resolver is available: {', '.join(refs[:8])}"
            f"{'...' if len(refs) > 8 else ''}. Upload the .bin buffers and "
            f"textures alongside the .gltf, or ingest a self-contained .glb."
        )
    try:
        return trimesh_mod.load(
            io.BytesIO(data), file_type=ext, force="scene", process=False, resolver=resolver
        )
    except FileNotFoundError as exc:
        # Only reachable for a required sidecar: trimesh treats optional ones
        # (mtllib, textures) as absent and continues.
        missed = list(getattr(resolver, "missed", None) or ()) or [str(exc)]
        raise MissingSidecarError(
            f"Source .{ext} could not be loaded because required sidecar file(s) "
            f"were not found next to it in the source prefix: "
            f"{', '.join(str(name) for name in missed[:8])}"
            f"{'...' if len(missed) > 8 else ''}. Upload them alongside the model, "
            f"or ingest a self-contained .glb."
        ) from exc


def _iter_mesh_instances(scene: Any) -> Iterator[tuple[str, Any, Any]]:
    """Yield ``(name, mesh, transform)`` for every mesh instance in *scene*.

    Walks the transform graph so each instance keeps its own world transform AND
    its own ``visual`` (materials are per-geometry; concatenating first would
    collapse them). Falls back to the flat ``scene.geometry`` mapping when the
    scene exposes no graph, and yields nothing for scenes without a geometry
    mapping at all (callers then use the concatenation fallback).
    """
    geometry = getattr(scene, "geometry", None)
    if not isinstance(geometry, dict) or not geometry:
        return
    graph = getattr(scene, "graph", None)
    nodes = list(getattr(graph, "nodes_geometry", None) or ())
    if not nodes:
        for name, mesh in geometry.items():
            yield str(name), mesh, None
        return
    for node in nodes:
        transform, geom_name = graph[node]
        mesh = geometry.get(geom_name)
        if mesh is not None:
            yield f"{node}/{geom_name}", mesh, transform


def _linear_to_srgb(np: Any, values: Any) -> Any:
    """Convert linear 0-255 color components to sRGB-encoded 0-255.

    glTF ``baseColorFactor`` is defined in LINEAR space while the thumbnail is
    written as display-referred sRGB, so the factor must be encoded before it is
    drawn — otherwise mid-tone materials render noticeably darker than the same
    GLB shown in the asset-detail viewer (which does this in the GPU pipeline).
    Texture-sampled colors are already sRGB and skip this step.
    """
    linear = np.clip(np.asarray(values, dtype=np.float64) / 255.0, 0.0, 1.0)
    encoded = np.where(
        linear <= 0.0031308, linear * 12.92, 1.055 * np.power(linear, 1.0 / 2.4) - 0.055
    )
    return encoded * 255.0


def _per_face_from_vertex(np: Any, colors: Any, faces: Any) -> Any | None:
    """Average per-vertex RGBA into per-face RGB (uint8), or None if unusable."""
    c = np.asarray(colors)
    if c.ndim != 2 or c.shape[1] < 3 or c.shape[0] <= int(faces.max()):
        return None
    return c[faces][:, :, :3].mean(axis=1).astype(np.uint8)


def _texture_vertex_colors(np: Any, mesh: Any, visual: Any) -> Any | None:
    """Sample a base-color texture at the mesh UVs, or None when unavailable.

    Probing ``material.image`` is not enough — trimesh leaves it unset for glTF
    ``PBRMaterial`` even when ``baseColorTexture`` carries the image — so we ask
    ``to_color()`` and validate the result instead: material-only visuals return a
    degenerate (non per-vertex) array, which the shape check rejects.
    """
    if getattr(visual, "uv", None) is None:
        return None
    try:
        colors = np.asarray(visual.to_color().vertex_colors)
    except Exception:  # noqa: BLE001 — a color miss must never fail the step
        return None
    n_vertices = np.asarray(mesh.vertices).reshape(-1, 3).shape[0]
    if colors.ndim != 2 or colors.shape[1] < 3 or colors.shape[0] != n_vertices:
        return None
    return colors


def _material_image(material: Any) -> Any | None:
    """Base-color image of *material* (SimpleMaterial or glTF PBRMaterial)."""
    for attr in ("image", "baseColorTexture"):
        image = getattr(material, attr, None)
        if image is not None:
            return image
    return None


def _material_image_color(np: Any, material: Any, n_faces: int) -> Any | None:
    """Uniform per-face RGB from the AVERAGE of the base-color texture.

    Used when a mesh has a texture but no usable UVs (common for OBJ exports that
    lose ``vt`` data, and for glTF where the factor is a meaningless white
    alongside the texture): the texture's mean color is far closer to what the
    viewer shows than the white factor would be. Downscaled first so an 8K map
    costs nothing.

    The texture deliberately WINS over the factor instead of being multiplied by
    it as glTF specifies: trimesh substitutes its own gray default
    (``[102, 102, 102]``) for ``baseColorFactor`` on texture-only materials, and
    multiplying by that would darken every textured mesh by ~40%. Losing a real
    factor tint on the rare factor×texture material is the cheaper mistake.
    """
    image = _material_image(material)
    if image is None:
        return None
    try:
        sample = np.asarray(image.convert("RGB").resize((8, 8)), dtype=np.float64)
    except Exception:  # noqa: BLE001 — an unreadable texture is not an error
        return None
    rgb = np.clip(sample.reshape(-1, 3).mean(axis=0), 0, 255).astype(np.uint8)
    return np.tile(rgb, (n_faces, 1))


def _material_face_color(np: Any, material: Any, n_faces: int) -> Any | None:
    """Uniform per-face RGB from the material's base color, or None."""
    if material is None:
        return None
    base = getattr(material, "baseColorFactor", None)
    if base is not None:
        rgb = _linear_to_srgb(np, np.asarray(base, dtype=np.float64)[:3])
    else:
        main = getattr(material, "main_color", None)
        if main is None:
            return None
        rgb = np.asarray(main, dtype=np.float64)[:3]
    rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    return np.tile(rgb, (n_faces, 1))


def _face_colors(np: Any, mesh: Any) -> Any | None:
    """Per-face RGB albedo (uint8, ``(F, 3)``) for *mesh*, or None if uncolored.

    Resolution order mirrors how a glTF viewer shades the same mesh: explicit face
    colors, then vertex colors, then a UV-sampled base-color texture, then that
    texture's average color when UVs are unusable, then the material's flat base
    color. ``None`` means "this mesh carries no color information" and lets the
    rasterizer apply its fallback tint.
    """
    visual = getattr(mesh, "visual", None)
    if visual is None:
        return None
    faces = np.asarray(getattr(mesh, "faces", ()), dtype=np.int64).reshape(-1, 3)
    if faces.shape[0] == 0:
        return None

    kind = getattr(visual, "kind", None)
    if kind == "face":
        colors = np.asarray(visual.face_colors)
        if colors.ndim == 2 and colors.shape[0] == faces.shape[0]:
            return colors[:, :3].astype(np.uint8)
        return None
    if kind == "vertex":
        return _per_face_from_vertex(np, visual.vertex_colors, faces)
    if kind == "texture":
        sampled = _texture_vertex_colors(np, mesh, visual)
        if sampled is not None:
            per_face = _per_face_from_vertex(np, sampled, faces)
            if per_face is not None:
                return per_face
        material = getattr(visual, "material", None)
        # Explicit None checks: numpy arrays have no usable truthiness.
        from_image = _material_image_color(np, material, faces.shape[0])
        if from_image is not None:
            return from_image
        return _material_face_color(np, material, faces.shape[0])
    return None


def _concatenated_geometry(scene: Any) -> tuple[Any, Any, Any]:
    """Fallback flattening for scenes without a usable geometry mapping."""
    mesh = scene.to_mesh() if hasattr(scene, "to_mesh") else scene.dump(concatenate=True)
    if getattr(mesh, "visual", None) is None:
        return mesh.vertices, mesh.faces, None
    import numpy as np  # noqa: PLC0415 — lazy: container-only dependency

    return mesh.vertices, mesh.faces, _face_colors(np, mesh)


def _scene_geometry(scene: Any) -> tuple[Any, Any, Any]:
    """Flatten a Scene into ``(vertices, faces, face_colors)`` for rendering.

    Studio-scaffolding geometry tagged by ``blend-to-glb`` (:data:`RIG_MARKER`) is
    excluded, matching the frontend viewer, which hides it by default. That
    matters now that materials are honored: emissive softbox planes and studio
    shells would otherwise paint their blown-out white over the subject.
    """
    instances = [
        (name, mesh, transform)
        for name, mesh, transform in _iter_mesh_instances(scene)
        if getattr(mesh, "faces", None) is not None
    ]
    subject = [inst for inst in instances if RIG_MARKER not in inst[0]]
    if subject:
        instances = subject
    if not instances:
        return _concatenated_geometry(scene)

    import numpy as np  # noqa: PLC0415 — lazy: container-only dependency
    from render import BASE_COLOR  # noqa: PLC0415

    all_vertices: list[Any] = []
    all_faces: list[Any] = []
    all_colors: list[Any] = []
    any_color = False
    offset = 0
    for _name, mesh, transform in instances:
        v = np.asarray(mesh.vertices, dtype=np.float64).reshape(-1, 3)
        f = np.asarray(mesh.faces, dtype=np.int64).reshape(-1, 3)
        if v.shape[0] == 0 or f.shape[0] == 0:
            continue
        if transform is not None:
            matrix = np.asarray(transform, dtype=np.float64)
            if matrix.shape == (4, 4):
                v = v @ matrix[:3, :3].T + matrix[:3, 3]
        colors = _face_colors(np, mesh)
        if colors is None:
            colors = np.tile(np.asarray(BASE_COLOR, dtype=np.uint8), (f.shape[0], 1))
        else:
            any_color = True
        all_vertices.append(v)
        all_faces.append(f + offset)
        all_colors.append(colors)
        offset += v.shape[0]

    if not all_vertices:
        return _concatenated_geometry(scene)

    return (
        np.vstack(all_vertices),
        np.vstack(all_faces),
        np.vstack(all_colors) if any_color else None,
    )


def _is_colour_swatch(image: Any) -> bool:
    """Whether *image* is the 2x2 single-colour swatch trimesh synthesises for a FLAT colour.

    trimesh turns an OBJ material's ``Kd`` (and other colour-only materials) into a
    ``SimpleMaterial`` whose ``image`` is a uniform 2x2 RGBA tile
    (``trimesh.visual.material.color_image``). Counting those as textures reported five
    for a fox OBJ whose ``.mtl`` has no texture map at all (found on the 3D test assets).
    """
    if getattr(image, "size", None) != (2, 2):
        return False
    try:
        return len(set(image.getdata())) == 1
    except Exception:  # noqa: BLE001 - not a PIL image: not trimesh's swatch either
        return False


def _welded(mesh: Any) -> Any:
    """A copy of *mesh* with coincident vertices merged BY POSITION, for measuring.

    The source is loaded with ``process=False`` (the proxy must not alter it), so an STL —
    stored as an unwelded triangle soup — arrives with three vertices per triangle and no
    shared edges. Counted raw, a closed 878-triangle bracket reported 2,634 vertices and
    ``isWatertight: false`` (found on the 3D test assets), which is wrong on exactly the
    property 3D-print users filter by. UVs and normals are ignored for the merge: the
    question is the SHAPE, and a seam split by texture coordinates is still one surface.

    Returns *mesh* itself when it cannot be welded (no ``copy`` / ``merge_vertices``).
    """
    if not (hasattr(mesh, "copy") and hasattr(mesh, "merge_vertices")):
        return mesh
    welded = mesh.copy()
    welded.merge_vertices(merge_tex=True, merge_norm=True)
    return welded


def model_stats(scene: Any, ext: str) -> dict[str, Any]:
    """The ``technical.model`` namespace value for a loaded scene.

    Field names are the catalog block's own (``schema/domain/catalog.py``), camelCase,
    so update-asset-metadata can write this dict as-is at grain=asset.

    ``vertexCount`` and ``isWatertight`` are measured on position-welded copies (see
    :func:`_welded`), so one model reports the same shape whether it arrives as an indexed
    GLB or as an STL triangle soup.

    Measured on the scene ALREADY loaded for the proxy and thumbnail — nothing here reads
    the source again. Counts are per rendered INSTANCE (a mesh placed three times counts
    three times), because that is the geometry the viewer draws; ``isWatertight`` is per
    distinct geometry, because instancing cannot open or close a surface.

    Keys are omitted rather than guessed: ``units`` only when the file declares them,
    bounds only when the scene has extents.
    """
    import numpy as np  # noqa: PLC0415 - heavy; loaded with trimesh in the image

    instances = list(_iter_mesh_instances(scene))
    if instances:
        meshes = [mesh for _name, mesh, _t in instances]
        geometries = list(getattr(scene, "geometry", {}).values())
    else:
        # A bare Trimesh (single-mesh formats) or a scene without a geometry mapping.
        mesh = scene.to_mesh() if hasattr(scene, "to_mesh") else scene
        meshes = geometries = [mesh]

    # Weld each DISTINCT geometry once; instances share their geometry's welded copy.
    welded: dict[int, Any] = {id(g): _welded(g) for g in geometries}
    for m in meshes:
        if id(m) not in welded:
            welded[id(m)] = _welded(m)

    def _rows(array: Any) -> int:
        return int(np.asarray(array).reshape(-1, 3).shape[0])

    vertex_count = sum(_rows(welded[id(m)].vertices) for m in meshes)
    triangle_count = sum(_rows(m.faces) for m in meshes)

    materials: dict[int, Any] = {}
    textures: set[int] = set()
    for geometry in geometries:
        material = getattr(getattr(geometry, "visual", None), "material", None)
        if material is None:
            continue
        materials[id(material)] = material
        image = _material_image(material)
        if image is not None and not _is_colour_swatch(image):
            textures.add(id(image))

    stats: dict[str, Any] = {
        "sourceFormat": ext.lstrip(".").lower(),
        "meshCount": len(meshes),
        "vertexCount": vertex_count,
        "triangleCount": triangle_count,
        "materialCount": len(materials),
        "textureCount": len(textures),
        "isWatertight": bool(geometries)
        and all(bool(getattr(welded[id(g)], "is_watertight", False)) for g in geometries),
    }
    extents = getattr(scene, "extents", None)
    if extents is not None:
        x, y, z = (float(v) for v in np.asarray(extents).reshape(-1)[:3])
        stats.update(boundsX=round(x, 6), boundsY=round(y, 6), boundsZ=round(z, 6))
    units = getattr(scene, "units", None)
    if isinstance(units, str) and units.strip():
        stats["units"] = units.strip()
    return stats


def _build_resolver(ctx: NodeContext, bucket: str, key: str, log: logging.Logger) -> Any:
    """Build the S3 sidecar resolver, or None when it cannot be constructed.

    Import is lazy + guarded so a resolver problem degrades instead of raising
    here. For OBJ/PLY/STL/OFF that degradation is complete — trimesh loads
    geometry only, the pre-existing behavior. For a plain glTF it is not:
    :func:`_load_scene` turns a missing resolver into an explicit
    :class:`MissingSidecarError` because external buffers hold the geometry.
    """
    try:
        from s3_resolver import S3SiblingResolver  # noqa: PLC0415

        return S3SiblingResolver(ctx.s3.client, bucket, key, log=log)
    except Exception:  # noqa: BLE001 — degrade to geometry-only, never fail here
        log.warning("model-proxy: sidecar resolver unavailable", exc_info=True)
        return None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Normalize the source model to GLB + render a thumbnail; persist both.

    Returns:
        NodeOutput whose ``data`` carries ``model`` and ``thumbnail`` managed
        components (ready for representation-register), plus ``asset_id``.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id_cfg = config.get("asset_id")
    resolved_asset_id, tenant_id = resolve_asset_identity(data, ctx)
    asset_id = (asset_id_cfg or "").strip() or resolved_asset_id
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.asset_id or an "
            "ingest payload carrying detail.asset_id."
        )

    source_uri = resolve_source_uri(config, data, asset_id, tenant_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)
    ext = _source_extension(src_key)

    if ext in UNSUPPORTED_EXTENSIONS:
        raise UnsupportedModelFormatError(
            f"Source format .{ext} requires a proprietary SDK/DCC to convert "
            f"faithfully and is not supported by model-proxy. Supported: "
            f"{', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedModelFormatError(
            f"Unrecognized 3D source format .{ext or '?'}. Supported: "
            f"{', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )

    thumb_dim = int(config.get("thumbnail_dimension") or DEFAULT_THUMB_DIM)
    quality = int(config.get("output_quality") or DEFAULT_QUALITY)

    # Explicit `is None` test: `False` is meaningful, and `config.get(...) or True`
    # would silently ignore an opt-out.
    _lossless_cfg = config.get("thumbnail_lossless")
    thumbnail_lossless = (
        DEFAULT_THUMBNAIL_LOSSLESS if _lossless_cfg is None else bool(_lossless_cfg)
    )

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    log.info(
        "model-proxy: normalizing to GLB + rendering thumbnail",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "source_format": ext,
            "thumbnail_dim": thumb_dim,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1. Fetch source bytes.
    src_obj = ctx.s3.client.get_object(Bucket=src_bucket, Key=src_key)
    src_bytes = src_obj["Body"].read()

    # 2. Load with trimesh; normalize/re-export as GLB. Multi-file sources
    #    (OBJ + MTL + textures, plain glTF + buffers) resolve their sidecars
    #    from the source's own S3 prefix — unresolvable ones are skipped, so
    #    the load degrades to geometry-only rather than failing.
    trimesh_mod = _load_trimesh()
    resolver = _build_resolver(ctx, src_bucket, src_key, log)
    scene = _load_scene(trimesh_mod, src_bytes, ext, resolver)
    glb_bytes = bytes(scene.export(file_type="glb"))

    # 2b. Scene facts for technical.model, from the scene already in memory. A failure
    #     here must not cost the proxy: the stats are metadata, the proxy is the
    #     deliverable. Logged and emitted as just the format, so the write still records
    #     what is known.
    # A converting chain (blend-to-glb -> here) names the ORIGINAL format explicitly;
    # otherwise the facts would call a Blender project a GLB.
    stats_format = str(config.get("source_format") or "").strip().lstrip(".") or ext
    try:
        technical = model_stats(scene, stats_format)
    except Exception as exc:  # noqa: BLE001 - never fail the proxy over its metadata
        log.warning(
            "model-proxy: scene statistics unavailable",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        technical = {"sourceFormat": stats_format.lower()}

    # 3. Render the thumbnail from the flattened geometry (no GL). Face colors
    #    come from the source materials so the card matches the viewer.
    vertices, faces, face_colors = _scene_geometry(scene)
    thumb_bytes = _render_thumbnail_webp(
        vertices,
        faces,
        dimension=thumb_dim,
        quality=quality,
        lossless=thumbnail_lossless,
        face_colors=face_colors,
    )

    # 4. Publish both: stage each in THIS step's folder, then copy to the
    #    Derived bucket (managed origin, tenant-scoped keys). The staged copies
    #    are what make these outputs inspectable in step evidence after the
    #    run; they expire with the 90-day execution lifecycle.
    model_rep = f"rep-{uuid.uuid4().hex[:8]}"
    thumb_rep = f"rep-{uuid.uuid4().hex[:8]}"
    model_key = _derived_key(tenant_id, asset_id, model_rep, "model.glb")
    thumb_key = _derived_key(tenant_id, asset_id, thumb_rep, "thumbnail.webp")

    model_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="model.glb",
        body=glb_bytes,
        content_type="model/gltf-binary",
        destination_uri=f"s3://{derived_bucket}/{model_key}",
    )
    thumb_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="thumbnail.webp",
        body=thumb_bytes,
        content_type="image/webp",
        destination_uri=f"s3://{derived_bucket}/{thumb_key}",
    )

    model_component = {
        "uri": model_uri,
        "bucket": derived_bucket,
        "key": model_key,
        "origin": "managed",
        "components": [
            {
                "kind": "model",
                "format": "glb",
                "locations": [derived_location(model_uri, bucket=derived_bucket)],
            }
        ],
        "technical": {
            "mediaType": "model",
            "format": "glb",
            "source_format": ext,
            "size_bytes": len(glb_bytes),
        },
    }
    thumbnail_component = {
        "uri": thumb_uri,
        "bucket": derived_bucket,
        "key": thumb_key,
        "origin": "managed",
        "components": [
            {
                "kind": "image",
                "format": "webp",
                "locations": [derived_location(thumb_uri, bucket=derived_bucket)],
            }
        ],
        "technical": {
            "mediaType": "image",
            "format": "webp",
            "width": thumb_dim,
            "height": thumb_dim,
            "size_bytes": len(thumb_bytes),
        },
    }

    log.info(
        "MODEL_PROXY_COMPLETED",
        extra={
            "journal_event": "MODEL_PROXY_COMPLETED",
            "asset_id": asset_id,
            "model_uri": model_uri,
            "thumbnail_uri": thumb_uri,
            # Diagnostics for colorless thumbnails: whether the source carried
            # any material color, and which sidecars were/weren't resolved.
            "thumbnail_colored": face_colors is not None,
            "sidecars_loaded": len(getattr(resolver, "loaded", ())),
            "sidecars_missed": len(getattr(resolver, "missed", ())),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI for composability in linear chains.
            "source_uri": source_uri,
            "model": model_component,
            "thumbnail": thumbnail_component,
            # The technical.model namespace value (see model_stats), for
            # update-asset-metadata at grain=asset, sourcePath=technical_metadata.
            "technical_metadata": technical,
        }
    )
