"""The sync step's manifest check and the ``SpaceManifest`` model must agree.

The sync step (``frontend/scripts/sync-spaces.mjs``) validates manifests against the JSON Schema
generated from the model. This test runs both on the same manifests and fails when they give
different verdicts, which is what drift between the model and the schema (or a keyword the
node check cannot enforce) looks like from the outside. It also fails when the committed
schema differs from the model's output.
"""

from __future__ import annotations

import copy
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "layers" / "shared-utilities" / "python"))

from pydantic import ValidationError  # noqa: E402

# Imported by name: the backend and infra ruff configs disagree on whether shared_utilities
# is first-party, so a plain import cannot satisfy the import order of both.
SpaceManifest = importlib.import_module("shared_utilities.space_manifest").SpaceManifest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

GOOD = {
    "id": "demo",
    "name": "Demo",
    "icon": "Sparkles",
    "description": "A demo Space.",
    "version": "1.0.0",
    "entry": "src/index.tsx",
    "scopes": ["assets:read", "spaces.demo:open"],
    "handles": [{"kind": "asset", "route": "/asset"}],
    "example": False,
    "accent": "teal",
    "tagline": "A short line",
}

CASES: dict[str, dict] = {
    "good": {},
    "no handles key": {"handles": None},
    "unknown key": {"extra": 1},
    "accent outside the eight": {"accent": "magenta"},
    "every accent": {"accent": "slate"},
    "tagline at the limit": {"tagline": "x" * 40},
    "tagline over the limit": {"tagline": "x" * 41},
    "description at the limit": {"description": "x" * 200},
    "description over the limit": {"description": "x" * 201},
    "empty name": {"name": ""},
    "uppercase id": {"id": "Demo"},
    "id with a dot": {"id": "de.mo"},
    "id with a hyphen run": {"id": "de--mo"},
    "id too long": {"id": "a" * 33},
    "id one char": {"id": "a"},
    "reserved id": {"id": "shell"},
    "valid id plus a newline": {"id": "demo\n"},
    "reserved id plus a newline": {"id": "shell\n"},
    "newline before a valid id": {"id": "\ndemo"},
    "id that starts with the reserved id": {"id": "shell-two"},
    "id that ends with the reserved id": {"id": "my-shell"},
    "entry elsewhere": {"entry": "src/other.tsx"},
    "version with v": {"version": "v1.0.0"},
    "scope in capitals": {"scopes": ["Assets:Read"]},
    "scope without colon": {"scopes": ["assets"]},
    "handle kind unknown": {"handles": [{"kind": "video", "route": "/x"}]},
    "handle extra key": {"handles": [{"kind": "asset", "route": "/x", "y": 1}]},
    "handle route without slash": {"handles": [{"kind": "asset", "route": "x"}]},
    "example as string": {"example": "yes"},
    "scopes not a list": {"scopes": "assets:read"},
}


def _manifest(patch: dict) -> dict:
    data = copy.deepcopy(GOOD)
    for key, value in patch.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def _model_accepts(data: dict) -> bool:
    try:
        SpaceManifest.model_validate(data)
    except ValidationError:
        return False
    return True


def _sync_accepts(tmp: Path, data: dict) -> bool:
    """Run the sync with the Space folder named after the manifest's own id."""
    ext = tmp / "extensions" / "spaces"
    version_dir = ext / str(data["id"]) / "1.0.0"  # the manifest says 1.0.0 in every valid case
    (version_dir / "src").mkdir(parents=True)
    (version_dir / "src" / "index.tsx").write_text("export default () => null\n")
    (version_dir / "space-manifest.json").write_text(json.dumps(data))
    shutil.copy(REPO / "extensions/spaces/space-manifest.schema.json", ext)
    (tmp / "frontend" / "scripts").mkdir(parents=True)
    (tmp / "frontend" / "src").mkdir(parents=True)
    shutil.copy(REPO / "frontend/scripts/sync-spaces.mjs", tmp / "frontend/scripts")
    proc = subprocess.run(
        [NODE, str(tmp / "frontend/scripts/sync-spaces.mjs")],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


@pytest.mark.parametrize("name", list(CASES))
def test_sync_and_model_agree(name: str, tmp_path: Path) -> None:
    data = _manifest(CASES[name])
    assert _sync_accepts(tmp_path, data) is _model_accepts(data), name


def test_committed_schema_is_the_models_schema() -> None:
    on_disk = json.loads((REPO / "extensions/spaces/space-manifest.schema.json").read_text())
    assert on_disk == SpaceManifest.model_json_schema()
