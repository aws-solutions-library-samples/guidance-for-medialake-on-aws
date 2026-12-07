"""Shared fixtures for the templates infra tests.

Re-exports the moto harness defined in ``test_publisher`` so every infra test
resolves it as an ordinary pytest fixture rather than importing it by name —
which trips F811 when the fixture parameter shadows the import.
"""

from __future__ import annotations

from .test_publisher import harness  # noqa: F401
