"""Shared test fixtures for Lambda Layers tests."""

import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def temp_dir():
    """Create a temporary directory for tests."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def valid_pyproject_content():
    """Return valid pyproject.toml content."""
    return """[project]
name = "test-layer"
version = "0.1.0"
description = "Test layer"
requires-python = ">=3.11"
dependencies = [
    "pydantic>=2.0.0",
]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
"""


@pytest.fixture
def valid_layer_dir(temp_dir, valid_pyproject_content):
    """Create a valid layer directory structure."""
    layer_dir = temp_dir / "test-layer"
    layer_dir.mkdir()

    # Create pyproject.toml
    (layer_dir / "pyproject.toml").write_text(valid_pyproject_content)

    # Create src structure
    src_dir = layer_dir / "src" / "test_layer"
    src_dir.mkdir(parents=True)
    (src_dir / "__init__.py").write_text('"""Test layer."""')

    # Create tests directory
    tests_dir = layer_dir / "tests"
    tests_dir.mkdir()
    (tests_dir / "__init__.py").write_text('"""Tests."""')

    return layer_dir
