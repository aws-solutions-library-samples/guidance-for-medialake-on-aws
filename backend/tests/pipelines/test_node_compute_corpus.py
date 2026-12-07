"""Every node provisions exactly what it did before its ``compute`` block.

A one-time rewrite recorded, from each
manifest's old sizing keys, what the deploy provisioned: the profile table, the
manifest's overrides, Lambda's clamp, and the provisioner's Fargate and Batch rules.
This test resolves every manifest's ``compute`` block through the deploy worker and
compares (the rewrite changes no behaviour).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from workers.deploy_pipeline.handler import _resolve_node_sizing

_REPO = Path(__file__).resolve().parents[3]
_CORPUS = json.loads((Path(__file__).parent / "fixtures" / "node_compute_corpus.json").read_text())
_MANIFESTS = {
    f"{m['node_id']}@{m['version']}": m
    for m in (
        json.loads(p.read_text())
        for p in sorted((_REPO / "extensions" / "nodes").glob("*/*/node-manifest.json"))
    )
}


def test_every_rewritten_manifest_is_in_the_corpus() -> None:
    """The corpus covers every node the rewrite touched, and each still exists.

    A node authored after the rewrite was written with ``compute`` and had no old
    keys to compare, so it is not in it (181 nodes, the live-source nodes included).
    """
    assert set(_CORPUS) <= set(_MANIFESTS)
    assert len(_CORPUS) == 181


@pytest.mark.parametrize("key", sorted(_CORPUS))
def test_compute_provisions_what_the_old_keys_did(key: str) -> None:
    manifest = _MANIFESTS[key]
    expected = _CORPUS[key]["expected"]
    if manifest["execution_pattern"] == "eventbridge":
        assert "compute" not in manifest
        return
    sizing = _resolve_node_sizing({"compute": manifest["compute"]}, node_type=manifest["node_id"])
    assert {k: sizing.get(k) for k in expected} == expected
