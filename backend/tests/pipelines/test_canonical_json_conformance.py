"""Vendored canonical-JSON serializer conformance.

``domain.canonical_json`` is a vendored twin of the node-middleware layer
module. This suite pins it to the shared cross-runtime vectors at
``contracts/replay/canonical-json-vectors.json`` — the same file the
Python-layer and TypeScript suites assert — so all three implementations
fail together if any one drifts. A byte divergence silently breaks every
replay key.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.canonical_json import canonical_json, sha256_digest

_VECTORS_PATH = (
    Path(__file__).resolve().parents[3] / "contracts" / "replay" / "canonical-json-vectors.json"
)


@pytest.fixture(scope="module")
def vectors() -> list[dict]:
    doc = json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))
    assert doc["vectors"], "vectors file must not be empty"
    return doc["vectors"]


def test_every_vector_serializes_byte_identically(vectors: list[dict]):
    for vector in vectors:
        assert canonical_json(vector["input"]) == vector["canonical"], vector["name"]


def test_every_vector_digest_matches(vectors: list[dict]):
    for vector in vectors:
        assert sha256_digest(vector["input"]) == vector["sha256"], vector["name"]
