"""Heavy export recipes get the 2XLARGE staging container."""

from __future__ import annotations

import ast
from pathlib import Path

from models.runtime.packages import DirectoryPackageCatalog
from models.runtime.workers.build_resolver.handler import (
    HEAVY_RECIPES,
    STAGING_COMPUTE_DEFAULT,
    STAGING_COMPUTE_HEAVY,
    staging_compute_type,
)

REPO = Path(__file__).resolve().parents[5]


def test_the_heavy_set_matches_the_recipes_module() -> None:
    tree = ast.parse((REPO / "scripts" / "audio_model_exports.py").read_text())
    node = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "HEAVY_RECIPES"
    )
    names = {c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant)}
    assert names == set(HEAVY_RECIPES)


def test_the_decider_stages_on_2xlarge_and_others_on_large(real_registry) -> None:
    real_packages = DirectoryPackageCatalog(REPO / "extensions" / "models", real_registry)
    assert (
        staging_compute_type(real_packages.load("strands-decider-2b-v21-onnx-q8", "1.0.0"))
        == STAGING_COMPUTE_HEAVY
    )
    assert (
        staging_compute_type(real_packages.load("whisper-large-v3-turbo-ct2", "1.0.0"))
        == STAGING_COMPUTE_DEFAULT
    )
    assert (
        staging_compute_type(real_packages.load("whisper-small-onnx", "1.0.0"))
        == STAGING_COMPUTE_DEFAULT
    )
