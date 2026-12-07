"""``tag_studio_scaffolding`` against a stand-in ``bpy`` (Blender is not installed here).

The script runs under Blender's own Python, so ``bpy`` and ``mathutils`` are stubbed with just
what the tagging pass reads: mesh objects with a world matrix, a local bounding box, polygons
and a mesh datablock that may be shared between objects.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import types

import pytest

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "src" / "export_glb.py"


class _Vector(list):
    pass


class _Scale:
    """A world matrix that only scales, enough for world bounding boxes."""

    def __init__(self, factor: float) -> None:
        self.factor = factor

    def __matmul__(self, vector: _Vector) -> _Vector:
        return _Vector(c * self.factor for c in vector)


class _Mesh:
    def __init__(self, name: str, faces: int) -> None:
        self.name = name
        self.polygons = [None] * faces
        self.users = 0


class _Object:
    type = "MESH"
    material_slots: list = []

    def __init__(self, name: str, data: _Mesh, scale: float) -> None:
        self.name = name
        self.data = data
        data.users += 1
        self.matrix_world = _Scale(scale)
        self.bound_box = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]


@pytest.fixture
def export_glb(monkeypatch: pytest.MonkeyPatch):
    bpy = types.ModuleType("bpy")
    bpy.data = types.SimpleNamespace(objects=[])
    mathutils = types.ModuleType("mathutils")
    mathutils.Vector = _Vector
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    monkeypatch.setitem(sys.modules, "mathutils", mathutils)
    spec = importlib.util.spec_from_file_location("export_glb_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, bpy


def test_a_shared_mesh_datablock_is_not_tagged(export_glb) -> None:
    # The backdrop shares its mesh with a small instance beside the subject. Tagging the
    # shared datablock would put the marker on the instance's glTF mesh too, and the viewer
    # hides every marked mesh by default.
    module, bpy = export_glb
    subject = _Object("car", _Mesh("car-mesh", 5000), scale=1.0)
    shared = _Mesh("panel-mesh", 10)
    backdrop = _Object("backdrop", shared, scale=50.0)
    instance = _Object("panel", shared, scale=1.0)
    bpy.data.objects = [subject, backdrop, instance]

    assert module.tag_studio_scaffolding(module.RIG_MARKER) == 1
    assert backdrop.name == f"{module.RIG_MARKER}backdrop"
    assert instance.name == "panel"
    assert shared.name == "panel-mesh"


def test_a_mesh_used_only_by_the_scaffolding_is_tagged(export_glb) -> None:
    module, bpy = export_glb
    subject = _Object("car", _Mesh("car-mesh", 5000), scale=1.0)
    backdrop = _Object("backdrop", _Mesh("backdrop-mesh", 10), scale=50.0)
    bpy.data.objects = [subject, backdrop]

    assert module.tag_studio_scaffolding(module.RIG_MARKER) == 1
    assert backdrop.data.name == f"{module.RIG_MARKER}backdrop-mesh"
    assert subject.name == "car" and subject.data.name == "car-mesh"
