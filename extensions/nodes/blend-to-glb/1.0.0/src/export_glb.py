"""Blender-side export script — runs INSIDE ``blender --background``.

Usage (from the node handler)::

    blender --background --factory-startup /tmp/source.blend \
        --python export_glb.py -- /tmp/out/model.glb

Exports the loaded .blend scene as binary glTF 2.0 (GLB) using Blender's
bundled io_scene_gltf2 exporter.

Modifier strategy — clamp subdivision, then apply:

* Skipping modifiers entirely (``export_apply=False``) exports the raw
  subdivision-surface *cage* meshes — the proxy looks faceted and
  fragmented (panels with gaps) because the smoothing/stitching modifier
  never ran (bugatti.blend regression).
* Applying modifiers at authored levels explodes dense scenes
  (bugatti.blend: 515 MB GLB vs 139 MB unapplied).
* Clamping every subdivision modifier to level 1 and THEN applying keeps
  the smoothed, closed silhouette at a viewing-proxy-appropriate density
  (bugatti.blend: 307 MB raw export, ~144 MB after the downstream
  model-proxy trimesh normalization).

Studio-scaffolding layering — tag, don't delete:

Studio-style .blend scenes wrap the subject in a light rig (emissive
softbox planes) and a backdrop/studio shell. Rendered as-is in a web viewer
those planes glow pure white and blow out the frame. Deleting them would
lose author data, so instead detected scaffolding objects are RENAMED with
the ``__mlrig__`` marker prefix. Object/mesh names survive both the glTF
export and the downstream model-proxy trimesh normalization (verified on
the deployed bugatti proxy), so the frontend viewer can hide the rig layer
by default and offer a toggle to show it. The subject is protected via
spatial clustering around the most face-dense object — see
:func:`tag_studio_scaffolding`.

This file executes under Blender's own Python (bpy available), NOT the
Lambda runtime — do not import node_middleware here.
"""

import math
import sys

import bpy  # noqa: F401 — provided by Blender's embedded Python
from mathutils import Vector  # noqa: F401 — provided by Blender's embedded Python

#: Maximum subdivision-surface level applied on export. Level 1 preserves the
#: smoothed silhouette; higher authored levels are for offline renders, not
#: web viewing proxies.
MAX_SUBDIV_LEVEL = 1

#: Marker prefix for studio-scaffolding objects (light rigs, backdrops).
#: The frontend BabylonViewer hides meshes carrying this marker by default.
RIG_MARKER = "__mlrig__"

#: A material is emissive-dominant above this peak (strength × color) value.
EMISSIVE_PEAK_THRESHOLD = 0.5

#: Light-rig geometry (softbox planes, area-light cards) is trivially simple.
LIGHT_RIG_MAX_FACES = 256

#: Backdrops/cycloramas/studio shells are far larger than the subject but can
#: still be face-dense (studio walls); cap kept only as a sanity guard.
BACKDROP_MAX_FACES = 150_000
BACKDROP_SIZE_RATIO = 2.5

#: Padding around the seed (subject) bounding box, as a fraction of the seed
#: box diagonal, when deciding whether an emissive candidate belongs to the
#: subject. Tight on purpose: genuine emissive parts (headlights, brake
#: lights, neon strips) sit ON the subject, while softbox planes hover
#: around/above it.
LIGHT_RIG_PADDING = 0.15


def clamp_subdivision(max_level: int) -> int:
    """Clamp every SUBSURF modifier to *max_level*; return how many changed."""
    clamped = 0
    for obj in bpy.data.objects:
        for mod in getattr(obj, "modifiers", []):
            if mod.type != "SUBSURF":
                continue
            if mod.levels > max_level or mod.render_levels > max_level:
                clamped += 1
            mod.levels = min(mod.levels, max_level)
            mod.render_levels = min(mod.render_levels, max_level)
    return clamped


def _input_scalar(node, name: str, default: float) -> float:
    """Unlinked scalar input value of *node*, or *default*."""
    sock = node.inputs.get(name)
    if sock is None or sock.is_linked:
        return default
    try:
        return float(sock.default_value)
    except (TypeError, ValueError):
        return default


def _input_color_peak(node, *names: str) -> float:
    """Peak RGB component of the first resolvable color input (1.0 if linked)."""
    for name in names:
        sock = node.inputs.get(name)
        if sock is None:
            continue
        if sock.is_linked:
            return 1.0  # texture-driven — assume it can reach full brightness
        try:
            return max(float(c) for c in tuple(sock.default_value)[:3])
        except (TypeError, ValueError):
            continue
    return 1.0


def material_emission_peak(mat) -> float:
    """Peak emission (strength × color) contributed by *mat*, 0.0 if none."""
    if mat is None or not getattr(mat, "use_nodes", False) or mat.node_tree is None:
        return 0.0
    peak = 0.0
    for node in mat.node_tree.nodes:
        if node.type == "EMISSION":
            strength = _input_scalar(node, "Strength", 1.0)
            peak = max(peak, strength * _input_color_peak(node, "Color"))
        elif node.type == "BSDF_PRINCIPLED":
            strength = _input_scalar(node, "Emission Strength", 0.0)
            # Blender 4.x names the socket "Emission Color"; 3.x "Emission".
            peak = max(peak, strength * _input_color_peak(node, "Emission Color", "Emission"))
    return peak


def _object_emissive_dominant(obj) -> bool:
    """True when every material slot on *obj* is strongly emissive."""
    materials = [slot.material for slot in obj.material_slots if slot.material]
    if not materials:
        return False
    return all(material_emission_peak(mat) >= EMISSIVE_PEAK_THRESHOLD for mat in materials)


def tag_studio_scaffolding(marker: str) -> int:
    """Rename detected studio-scaffolding objects with *marker*; return count.

    Studio-style scenes wrap the subject in walls, floors, backdrops and
    emissive softbox planes — often face-DENSE (studio shells can out-poly
    the car), so face-coverage alone cannot separate subject from set.
    Spatial clustering does:

    * seed — the single most face-dense object is (part of) the subject,
    * light rig — trivially low-poly, every material strongly emissive, and
      centered outside the tightly padded seed box (softbox planes / sun
      cards hover around the subject; genuine emissive parts — headlights,
      brake lights, neon strips — sit on it and are protected),
    * backdrop/shell — anything with a world extent far larger than the
      seed's (walls, floors, cycloramas), wherever its center sits.
    """
    meshes = [o for o in bpy.data.objects if o.type == "MESH" and o.data is not None]
    if not meshes:
        return 0

    face_counts = {obj.name: len(obj.data.polygons) for obj in meshes}

    def _world_bbox(obj) -> tuple[list[float], list[float]]:
        corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        lo = [min(c[i] for c in corners) for i in range(3)]
        hi = [max(c[i] for c in corners) for i in range(3)]
        return lo, hi

    seed = max(meshes, key=lambda o: face_counts[o.name])
    if face_counts[seed.name] == 0:
        return 0
    seed_lo, seed_hi = _world_bbox(seed)
    diagonal = math.dist(seed_lo, seed_hi)
    if diagonal <= 0:
        return 0
    pad = diagonal * LIGHT_RIG_PADDING
    box_lo = [seed_lo[i] - pad for i in range(3)]
    box_hi = [seed_hi[i] + pad for i in range(3)]
    # All sizes from world bboxes — obj.dimensions ignores parent transforms,
    # which makes cross-object comparisons meaningless in nested scenes.
    seed_extent = max(seed_hi[i] - seed_lo[i] for i in range(3))

    tagged = 0
    for obj in meshes:
        if obj is seed or obj.name.startswith(marker):
            continue
        lo, hi = _world_bbox(obj)
        center = [(lo[i] + hi[i]) / 2.0 for i in range(3)]
        extent = max(hi[i] - lo[i] for i in range(3))
        inside = all(box_lo[i] <= center[i] <= box_hi[i] for i in range(3))
        oversized = extent > BACKDROP_SIZE_RATIO * seed_extent
        faces = face_counts[obj.name]
        is_light_rig = (
            not inside and faces <= LIGHT_RIG_MAX_FACES and _object_emissive_dominant(obj)
        )
        is_backdrop = oversized and faces <= BACKDROP_MAX_FACES
        if not (is_light_rig or is_backdrop):
            continue
        obj.name = f"{marker}{obj.name}"
        # Mesh data names also survive the pipeline, so tag the data block too, but only
        # when this object is its sole user. A datablock shared with another object (an
        # instanced mesh, possibly part of the subject) would carry the marker into that
        # object's glTF mesh name too, and the viewer would hide geometry that is not
        # scaffolding.
        if obj.data and obj.data.users == 1 and not obj.data.name.startswith(marker):
            obj.data.name = f"{marker}{obj.data.name}"
        tagged += 1
    return tagged


def main() -> None:
    argv = sys.argv
    if "--" not in argv:
        raise SystemExit("export_glb.py: missing '-- <output.glb>' argument")
    out_path = argv[argv.index("--") + 1]

    clamped = clamp_subdivision(MAX_SUBDIV_LEVEL)
    print(f"export_glb: clamped {clamped} subdivision modifiers to level {MAX_SUBDIV_LEVEL}")

    tagged = tag_studio_scaffolding(RIG_MARKER)
    print(f"export_glb: tagged {tagged} studio-scaffolding objects with {RIG_MARKER}")

    bpy.ops.export_scene.gltf(
        filepath=out_path,
        export_format="GLB",
        # Apply (clamped) modifiers so the proxy matches the modeled surface
        # instead of the raw subdivision cages — see module docstring.
        export_apply=True,
    )


if __name__ == "__main__":
    main()
