#!/usr/bin/env python3
"""Regenerate the cross-runtime canonical-JSON conformance vectors.

Run from the repo root:

    PYTHONPATH=layers/node-middleware-python/python \
        python3 contracts/scripts/generate_canonical_json_vectors.py

The Python serializer is the generator; both runtimes' test suites assert
byte-equality against the emitted ``canonical`` strings and ``sha256``
digests (a vector any runtime serializes differently fails CI).
"""

from __future__ import annotations

import json
from pathlib import Path

from medialake_node_core.canonical_json import canonical_json, sha256_digest

VECTORS: list[dict] = [
    {"name": "empty_object", "input": {}},
    {
        "name": "key_ordering_depth",
        "input": {"b": {"z": 1, "a": {"m": 2, "c": 3}}, "a": 1, "Z": True},
    },
    {
        "name": "null_dropped_in_objects_kept_in_arrays",
        "input": {
            "keep": [1, None, "x"],
            "drop": None,
            "nested": {"also_dropped": None, "v": 0},
        },
    },
    {
        "name": "unicode_keys_and_values",
        "input": {"é": "café", "emoji": "🎬 clip", "中文": "值", "mixed": "aZ_0-9"},
    },
    {
        "name": "string_escapes",
        "input": {
            "s": 'tab\there "quoted" back\\slash / solidus',
            "nl": "line1\nline2",
            "ctl": "bell",
        },
    },
    {
        "name": "number_forms",
        "input": {
            "int": 42,
            "neg": -7,
            "zero": 0,
            "float": 0.1,
            "big_integral": 1.5e16,
            "exp_pos": 1e21,
            "exp_neg": 1e-7,
            "boundary": 0.000001,
            "pi": 3.141592653589793,
            "large": 250000000000000000000.0,
        },
    },
    {"name": "booleans", "input": {"t": True, "f": False}},
    {
        "name": "representative_step_config",
        "input": {
            "output_format": "mp4",
            "resolution": {"width": 1280, "height": 720},
            "bitrate_kbps": 2500,
            "two_pass": False,
            "filters": ["deinterlace", "denoise"],
            "quality": 0.85,
            "labels": {"env": "prod", "team": "média"},
        },
    },
    {
        "name": "normalized_input_set",
        "input": [
            {
                "role": "source_video",
                "s3Uri": "s3://bucket/tenant/asset/source.mov",
                "checksum": {"algorithm": "CRC64NVME", "value": "AbC123=="},
                "contentType": "video/quicktime",
            },
            {"role": "overlay", "kind": "inline", "valueDigest": "sha256:deadbeef"},
        ],
    },
    {
        "name": "step_digest_source",
        "input": {
            "stepName": "proxy-transcode",
            "nodeId": "proxy-transcode",
            "nodeVersion": "v4.0.0",
            "runtime": "python3.13",
            "handlerIdentity": "handler.execute",
            "codePackageDigest": "sha256:0123456789abcdef",
            "replaySchemaVersion": "1",
            "outputContractVersion": "1",
        },
    },
]


def main() -> None:
    out = [
        {
            "name": v["name"],
            "input": v["input"],
            "canonical": canonical_json(v["input"]),
            "sha256": sha256_digest(v["input"]),
        }
        for v in VECTORS
    ]
    doc = {
        "$comment": (
            "Cross-runtime canonical-JSON conformance vectors. "
            "Both the Python (medialake_node_core.canonical_json) and TypeScript "
            "(node_middleware/canonical_json.ts) serializers MUST reproduce "
            "`canonical` byte-for-byte and `sha256` exactly for every vector. "
            "A divergence breaks every replay key. Regenerate via "
            "contracts/scripts/generate_canonical_json_vectors.py."
        ),
        "version": 1,
        "vectors": out,
    }
    path = Path(__file__).resolve().parent.parent / "replay" / "canonical-json-vectors.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {path} ({len(out)} vectors)")


if __name__ == "__main__":
    main()
