"""Regenerate contracts/pipeline-state/key-vectors.json from the backend key module.

    python contracts/pipeline-state/scripts/generate_key_vectors.py

The backend (``pipelines.domain.state_keys``), the Python node middleware
(``medialake_node_core.state``) and the JS node middleware (``node_middleware/state.ts``)
all assert against the output. Every deployed state row is keyed by these values,
so a diff here is a contract change: never edit the JSON by hand.
"""

from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(ROOT, "backend", "src", "pipelines"))

from domain import state_keys as k  # noqa: E402

TENANT = "tenant-a"
PIPELINE = "8f0c2d1e-5b7a-4c3e-9d2f-1a2b3c4d5e6f"

#: Raw group values: an underscore asset id (raw), the reserved index groups (raw),
#: the raw value "_" (hashed), the empty string (the sentinel), a 128- and a
#: 129-character value, and values with "#" and spaces (hashed).
GROUPS = [
    "01a1d51f5cab_9b7c045a44bd",
    "_index-0",
    "_index-7",
    "_",
    "",
    "src-1:42",
    "a" * 128,
    "a" * 129,
    "has#hash",
    "with space",
    "Ünïcode",
]

vectors: list[dict] = []
for partitions in (1, 8, 16):
    for raw in GROUPS:
        gk = k.encode_group(raw)
        for scope, extra in (
            ("pipeline", {}),
            ("step", {"instance_id": "n_1a2b3c4d"}),
        ):
            key = k.state_key(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                partitions=partitions,
                scope=scope,
                ns="e1",
                gk=gk,
                name="hour",
                **extra,
            )
            vectors.append(
                {
                    "tenant_id": TENANT,
                    "pipeline_id": PIPELINE,
                    "partitions": partitions,
                    "scope": scope,
                    "ns": "e1",
                    "group": raw,
                    "instance_id": extra.get("instance_id", ""),
                    "execution_id": "",
                    "name": "hour",
                    "revision": 3,
                    "nonce": "11111111-2222-3333-4444-555555555555",
                    "expected": {
                        "gk": gk,
                        "shard": k.shard_for(gk, partitions),
                        "PK": key["PK"],
                        "SK": key["SK"],
                        "overflow_key": k.overflow_key(
                            TENANT,
                            PIPELINE,
                            scope,
                            key["SK"],
                            3,
                            "11111111-2222-3333-4444-555555555555",
                        ),
                    },
                }
            )
for partitions in (1, 8, 16):
    for execution_id in ("exec-1", "8f0c2d1e-hour-0001-advance"):
        key = k.state_key(
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            partitions=partitions,
            scope="execution",
            ns="t2",
            execution_id=execution_id,
            name="found",
        )
        vectors.append(
            {
                "tenant_id": TENANT,
                "pipeline_id": PIPELINE,
                "partitions": partitions,
                "scope": "execution",
                "ns": "t2",
                "group": "",
                "instance_id": "",
                "execution_id": execution_id,
                "name": "found",
                "revision": 1,
                "nonce": "n",
                "expected": {
                    "gk": "",
                    "shard": k.shard_for(execution_id, partitions),
                    "PK": key["PK"],
                    "SK": key["SK"],
                    "overflow_key": k.overflow_key(
                        TENANT, PIPELINE, "execution", key["SK"], 1, "n"
                    ),
                },
            }
        )

trigger = {
    "tenant_id": TENANT,
    "pipeline_id": PIPELINE,
    "trigger_instance_id": "n_trigger1",
    "asset_id": "01a1d51f5cab_9b7c045a44bd",
    "updated_at": "2026-11-19T10:00:00Z",
    "expected": {
        "PK": k.trigger_pk(TENANT, PIPELINE),
        "SK": k.trigger_sk("n_trigger1", "01a1d51f5cab_9b7c045a44bd"),
        "single_flight_SK": k.single_flight_sk(k.encode_group("01a1d51f5cab_9b7c045a44bd")),
        "open_pk": k.open_pk(PIPELINE),
        "open_sk": k.open_sk("2026-11-19T10:00:00Z", PIPELINE),
        "state_pks_16": k.state_pks(TENANT, PIPELINE, 16),
    },
}

out = {
    "$comment": (
        "Golden pipeline-state keys, generated from backend/src/pipelines/domain/state_keys.py. "
        "The backend, the Python node middleware and the JS node middleware all assert against "
        "this file: every deployed state row is keyed by these values, so a change here is a "
        "contract change. Regenerate with contracts/pipeline-state/scripts/generate_key_vectors.py, "
        "never by hand."
    ),
    "version": 1,
    "vectors": vectors,
    "trigger": trigger,
}
path = os.path.join(ROOT, "contracts", "pipeline-state", "key-vectors.json")
with open(path, "w", encoding="utf-8") as fh:
    json.dump(out, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
print(f"wrote {len(vectors)} vectors to {path}")
