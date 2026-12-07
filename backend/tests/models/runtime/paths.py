"""Paths the runtime-model tests share (importable, unlike ``conftest.py``)."""

from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
#: The TEST registry: carries ``fake-local``. Never the production registry.
TEST_REGISTRY = FIXTURES / "registry.yaml"

REPO_ROOT = HERE.parents[3]
REAL_REGISTRY = REPO_ROOT / "extensions" / "model-runtime-drivers" / "registry.yaml"
REAL_EXCEPTIONS = REPO_ROOT / "extensions" / "model-runtime-drivers" / "exceptions"
MODELS_ROOT = REPO_ROOT / "extensions" / "models"
MOSS_MANIFEST = MODELS_ROOT / "moss-transcribe-diarize-0-9b" / "1.0.0" / "manifest.yaml"
RUNTIME_SRC = REPO_ROOT / "backend" / "src" / "models" / "runtime"
