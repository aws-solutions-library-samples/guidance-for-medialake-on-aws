"""Regenerate contracts/replay/step-identity-vectors.json from the Python replay module.

Run from anywhere with the node-middleware-python test environment:

    python contracts/replay/scripts/generate_step_identity_vectors.py

The Python and JS middleware tests both assert against the output. Regenerating
changes the replay keys every deployed pointer was written under, so treat a
diff here as a contract change.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(ROOT, "layers/node-middleware-python/python"))
os.environ["ENVIRONMENT"] = "dev"
from types import SimpleNamespace

from medialake_node_core.replay import build_step_identity, compute_step_replay_key


def _segment(start: int) -> dict:
    return {
        "kind": "asset_segment",
        "assetId": "asset-6",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": start, "rate": 1},
                "duration": {"value": 3, "rate": 1},
            },
        },
        "provenance": [{"namespace": "transcript", "version": 4, "rowId": "row-7"}],
    }


cases = [
    {
        "name": "minimal",
        "config": {},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "a" * 64},
        "inputs": {"asset_id": "asset-1", "asset_checksum": "CRC64NVME:AbC123=="},
    },
    {
        "name": "checksum object + runtime + handler",
        "config": {"quality": 80, "sizes": [256, 512], "mode": "fit"},
        "secret_redactions": {},
        "replay": {
            "allow_reuse": True,
            "code_package_digest": "sha256:" + "b" * 64,
            "runtime": "nodejs24.x",
            "handler_identity": "index.handler",
        },
        "inputs": {
            "asset_id": "asset-2",
            "asset_checksum": {"algorithm": "CRC64NVME", "value": "ZZ9/+=="},
        },
    },
    {
        "name": "ephemeral fields dropped",
        "config": {
            "x": 1,
            "correlation_id": "c-1",
            "nested": {"request_id": "r", "keep": True},
            "execution_prefix": "p/",
        },
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "c" * 64},
        "inputs": {"asset_id": "asset-3", "asset_checksum": "CRC64NVME:x"},
    },
    {
        "name": "secret in reference form",
        "config": {"token": "sk-live-abc123XYZ", "url": "https://h/?k=sk-live-abc123XYZ"},
        "secret_redactions": {"sk-live-abc123XYZ": "secret://tmdb"},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "d" * 64},
        "inputs": {"asset_id": "asset-4", "asset_checksum": "CRC64NVME:y"},
    },
    {
        "name": "unicode, floats, nulls, key order",
        "config": {
            "zeta": 1.5e16,
            "alpha": 1e-7,
            "émoji": "😀",
            "b": None,
            "list": [None, 0.1, -0.0, True],
            "A": "x",
        },
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "e" * 64},
        "inputs": {"asset_id": "asset-5", "asset_checksum": "CRC64NVME:z"},
    },
    {
        "name": "not reusable: no allow_reuse",
        "config": {},
        "secret_redactions": {},
        "replay": {"code_package_digest": "sha256:" + "f" * 64},
        "inputs": {"asset_id": "a", "asset_checksum": "CRC64NVME:q"},
    },
    {
        "name": "not reusable: no checksum",
        "config": {},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "f" * 64},
        "inputs": {"asset_id": "a"},
    },
    {
        "name": "anchored on the resolved subject",
        "config": {"mode": "fixed", "windowSeconds": 30},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "1" * 64},
        "inputs": {"schema": "trigger-output/2", "assetId": "asset-6", "execution_id": "dropped"},
        "subject": {"asset_id": "asset-6", "content_hash": "txAozkWpcmk="},
    },
    {
        "name": "fan-in: every source is part of the identity",
        "config": {},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "2" * 64},
        "inputs": {"items": [1, 2], "request_id": "dropped"},
        "extra_inputs": {"b_alias": {"uri": "s3://b/k"}, "a_alias": {"n": 3}},
        "subject": {"asset_id": "asset-7", "content_hash": "Q9=="},
    },
    {
        "name": "not reusable: subject without a content hash",
        "config": {},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "3" * 64},
        "inputs": {"assetId": "asset-8"},
        "subject": {"asset_id": "asset-8", "content_hash": ""},
    },
    {
        "name": "plain asset subject refs do not change the key",
        "config": {"mode": "fixed", "windowSeconds": 30},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "1" * 64},
        "inputs": {"schema": "trigger-output/2", "assetId": "asset-6", "execution_id": "dropped"},
        "subject": {"asset_id": "asset-6", "content_hash": "txAozkWpcmk="},
        "subject_inputs": [{"kind": "asset", "assetId": "asset-6"}],
    },
    {
        "name": "segment subject: the extent is part of the identity (2s+3s)",
        "config": {"mode": "fixed", "windowSeconds": 30},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "1" * 64},
        "inputs": {"schema": "trigger-output/2", "assetId": "asset-6", "execution_id": "dropped"},
        "subject": {"asset_id": "asset-6", "content_hash": "txAozkWpcmk="},
        "subject_inputs": [_segment(2)],
    },
    {
        "name": "segment subject: the extent is part of the identity (10s+3s)",
        "config": {"mode": "fixed", "windowSeconds": 30},
        "secret_redactions": {},
        "replay": {"allow_reuse": True, "code_package_digest": "sha256:" + "1" * 64},
        "inputs": {"schema": "trigger-output/2", "assetId": "asset-6", "execution_id": "dropped"},
        "subject": {"asset_id": "asset-6", "content_hash": "txAozkWpcmk="},
        "subject_inputs": [_segment(10)],
    },
    {
        "name": "not reusable: no code digest",
        "config": {},
        "secret_redactions": {},
        "replay": {"allow_reuse": True},
        "inputs": {"asset_id": "a", "asset_checksum": "CRC64NVME:q"},
    },
]
ctx_base = {
    "tenant_id": "tenant-a",
    "instance_id": "n_thumb",
    "node_id": "image-thumbnail",
    "version": "2.1.0",
}
out = []
for c in cases:
    ctx = SimpleNamespace(
        **ctx_base,
        config=c["config"],
        secret_redactions=c["secret_redactions"],
        subject_inputs=c.get("subject_inputs", []),
    )
    subject = SimpleNamespace(**c["subject"]) if c.get("subject") else None
    ident = build_step_identity(
        ctx=ctx,
        replay_block=c["replay"],
        inputs_data=c["inputs"],
        extra_inputs=c.get("extra_inputs"),
        subject=subject,
    )
    expected = None
    if ident is not None:
        expected = {
            "resolvedConfigDigest": ident.resolved_config_digest,
            "inputChecksum": ident.input_checksum,
            "declaredInputSetDigest": ident.declared_input_set_digest,
            "stepReplayKey": compute_step_replay_key(ident),
        }
    out.append({**c, "ctx": ctx_base, "environment": "dev", "expected": expected})
doc = {
    "$comment": "Golden step-replay identities, generated from the Python implementation (medialake_node_core.replay). Both middlewares assert against this file: a byte divergence silently breaks every replay key, so a change here is a contract change. Regenerate with contracts/replay/scripts/generate_step_identity_vectors.py, never by hand.",
    "version": 1,
    "vectors": out,
}
with open(os.path.join(ROOT, "contracts/replay/step-identity-vectors.json"), "w") as fh:
    fh.write(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
print(len(out), "vectors")
