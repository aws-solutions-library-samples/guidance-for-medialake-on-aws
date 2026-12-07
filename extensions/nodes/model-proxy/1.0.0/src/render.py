"""Headless flat-shaded mesh thumbnail rasterizer (numpy + Pillow, no GL).

Renders a triangle mesh to a square thumbnail with:

* mesh normalization (center + scale to the unit box),
* a fixed isometric-style camera (Y then X rotation, orthographic projection),
* painter's-algorithm depth ordering (back-to-front by mean face depth),
* Lambert (N·L) flat shading per face over a per-face albedo taken from the
  source materials (``face_colors``), so the thumbnail carries the model's
  real colors like the asset-detail viewer does. Without ``face_colors`` the
  render falls back to a single :data:`BASE_COLOR` tint.

Deliberately renderer-free: Lambda containers ship no GPU and software GL
stacks (OSMesa/EGL + pyrender) are heavy and fragile to build for arm64. A
painter's-algorithm fill gives deterministic, dependency-light thumbnails that
are more than adequate for search cards.
"""

from __future__ import annotations

import math
from typing import Any

# Camera angles (degrees) — a classic 3/4 view from slightly above.
_YAW_DEG = -35.0
_PITCH_DEG = 25.0

# Light direction (towards the mesh, in camera space) — normalized lazily.
_LIGHT = (0.35, 0.55, 0.76)

# Colors (RGB 0-255).
_BACKGROUND = (244, 246, 248)
#: Fallback albedo for geometry that carries no material/vertex color at all
#: (steel blue); shaded by N·L exactly like real material colors.
BASE_COLOR = (96, 132, 190)
_AMBIENT = 0.25  # floor so back-facing-ish faces stay visible


def _rotation_matrix(np: Any) -> Any:
    """Combined Y-then-X rotation matrix for the fixed camera."""
    yaw = math.radians(_YAW_DEG)
    pitch = math.radians(_PITCH_DEG)
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    rot_y = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]])
    rot_x = np.array([[1.0, 0.0, 0.0], [0.0, cp, -sp], [0.0, sp, cp]])
    return rot_x @ rot_y


def core_bounds(np: Any, vertices: Any) -> tuple[Any, Any]:
    """Density-aware mesh bounds: the 1st..99th percentile box per axis.

    Studio-style source scenes often contain a huge, low-poly backdrop
    (ground plane / cyclorama) around a dense subject. Min/max bounds frame
    that backdrop and shrink the subject to a speck; percentile bounds track
    where the vertex MASS is, so the subject fills the frame while sparse
    outlier geometry is ignored.
    """
    lo = np.percentile(vertices, 1.0, axis=0)
    hi = np.percentile(vertices, 99.0, axis=0)
    return lo, hi


def normalize_vertices(np: Any, vertices: Any) -> Any:
    """Center the mesh at the origin and scale its core extent to 1.0.

    Centering/scaling uses :func:`core_bounds` (vertex-density percentiles)
    so sparse outlier geometry (e.g. an oversized backdrop plane) cannot
    dominate the framing.
    """
    v = np.asarray(vertices, dtype=np.float64)
    lo, hi = core_bounds(np, v)
    center = (hi + lo) / 2.0
    v = v - center
    extent = float((hi - lo).max())
    if extent > 0:
        v = v / extent
    return v


def render_thumbnail(vertices: Any, faces: Any, *, dimension: int, face_colors: Any = None) -> Any:
    """Render ``(vertices, faces)`` to a square RGB PIL image.

    Args:
        vertices: (N, 3) array-like of vertex positions.
        faces: (M, 3) array-like of triangle vertex indices.
        dimension: Output width == height in pixels.
        face_colors: Optional (M, 3) array-like of uint8 RGB albedo per face
            (from the source materials/vertex colors). When omitted every face
            uses :data:`BASE_COLOR`.

    Returns:
        A ``PIL.Image.Image`` in RGB mode.

    Raises:
        ValueError: If the mesh has no faces or no vertices.
    """
    import numpy as np  # noqa: PLC0415 — lazy: container-only dependency
    from PIL import Image, ImageDraw  # noqa: PLC0415

    v = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
    f = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if v.shape[0] == 0 or f.shape[0] == 0:
        raise ValueError("Mesh has no renderable geometry (vertices/faces empty).")

    # Per-face albedo, kept aligned with ``f`` through every cull below. A
    # mismatched length is treated as absent rather than fatal — a colorless
    # thumbnail beats a failed pipeline step.
    albedo = None
    if face_colors is not None:
        albedo = np.asarray(face_colors, dtype=np.float64).reshape(-1, 3)
        if albedo.shape[0] != f.shape[0]:
            albedo = None
    if albedo is None:
        albedo = np.tile(np.asarray(BASE_COLOR, dtype=np.float64), (f.shape[0], 1))

    # 1. Normalize + rotate into camera space.
    v = normalize_vertices(np, v)

    # 1b. Cull outlier faces before rendering. Normalization put the core
    # (99th-percentile) box at the origin with extent 1.0 (subject within
    # ~±0.5) — any face with a vertex well outside it belongs to backdrop /
    # studio-light geometry. The painter's algorithm has no depth buffer, so
    # those huge faces would otherwise paint OVER the subject regardless of
    # framing.
    keep = (np.abs(v[f]) <= 0.75).all(axis=(1, 2))
    if bool(keep.any()) and not bool(keep.all()):
        f = f[keep]
        albedo = albedo[keep]

    v = v @ _rotation_matrix(np).T

    # 2. Orthographic projection to pixel coordinates with a 10% margin.
    # Span/center come from the density-aware core bounds (mirroring
    # normalize_vertices) so outlier geometry outside the core box cannot
    # re-expand the frame after rotation; it simply draws off-canvas.
    margin = 0.10
    lo2, hi2 = core_bounds(np, v[:, :2])
    span = max(float(hi2[0] - lo2[0]), float(hi2[1] - lo2[1]), 1e-9)
    scale = dimension * (1.0 - 2.0 * margin) / span
    cx = (float(hi2[0]) + float(lo2[0])) / 2.0
    cy = (float(hi2[1]) + float(lo2[1])) / 2.0
    px = (v[:, 0] - cx) * scale + dimension / 2.0
    py = dimension / 2.0 - (v[:, 1] - cy) * scale  # image Y grows downward

    # 3. Per-face normals + N·L shading.
    tri = v[f]  # (M, 3, 3)
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    lengths[lengths == 0] = 1.0
    normals = normals / lengths

    # 3b. Backface culling. The painter's algorithm has no depth buffer, so
    # interior shells (seats, engine bay, inner panels) whose mean depth sits
    # behind the body would otherwise paint over it and turn the render into
    # a dark inside-out silhouette. OBJ winding is not guaranteed consistent,
    # so instead of a strict sign test we drop only faces nearly edge-on or
    # facing away from the camera (+z) — the visible skin survives either
    # winding because |n_z| stays large for camera-facing surfaces.
    facing = np.abs(normals[:, 2])
    visible = facing > 0.05
    if bool(visible.any()) and not bool(visible.all()):
        f = f[visible]
        tri = tri[visible]
        normals = normals[visible]
        albedo = albedo[visible]

    light = np.asarray(_LIGHT, dtype=np.float64)
    light = light / np.linalg.norm(light)
    intensity = np.clip(np.abs(normals @ light), 0.0, 1.0)
    shade = _AMBIENT + (1.0 - _AMBIENT) * intensity  # (M,)

    # 4. Painter's algorithm — draw back-to-front by mean camera-space depth.
    # 3c. Screen-area outlier cull (dense meshes only). A single face covering
    # a large fraction of the frame inside a >10k-face mesh is residual
    # backdrop (e.g. a ground plane whose vertices sit inside the core box);
    # with no depth buffer it would blanket the subject. Real panels in dense
    # meshes are orders of magnitude smaller (bugatti.obj: largest genuine
    # panel ~0.7% of the frame vs the backdrop face's 9.4%).
    if f.shape[0] > 10_000:
        e1 = tri[:, 1, :2] - tri[:, 0, :2]
        e2 = tri[:, 2, :2] - tri[:, 0, :2]
        area = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
        small = area <= 0.05  # fraction of the unit frame
        if bool(small.any()) and not bool(small.all()):
            f = f[small]
            tri = tri[small]
            shade = shade[small]
            albedo = albedo[small]

    depth = tri[:, :, 2].mean(axis=1)
    order = np.argsort(depth)  # ascending z = farthest first (camera looks +z)

    image = Image.new("RGB", (dimension, dimension), _BACKGROUND)
    draw = ImageDraw.Draw(image)
    for idx in order:
        i0, i1, i2 = f[idx]
        color = tuple(int(c) for c in np.clip(albedo[idx] * shade[idx], 0, 255))
        draw.polygon(
            [
                (float(px[i0]), float(py[i0])),
                (float(px[i1]), float(py[i1])),
                (float(px[i2]), float(py[i2])),
            ],
            fill=color,
        )
    return image
