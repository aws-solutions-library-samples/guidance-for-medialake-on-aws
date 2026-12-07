"""Read-time Playback event enrichment.

``chunk_key`` never rides the canonical ``map.chunk.*`` event — SFN history
carries only the compiled state name and iteration index, and the ingest
derives ``map_run_id``/``chunk_id`` deterministically. Which items a chunk
holds (its display key) resolves ONLY from the immutable map-run manifest,
never reconstructed from mutable upstream input.

This module is that resolution: given a timeline page, look up each map
run's manifest (step row → ``map_manifest_uri`` → S3), and stamp
``chunk_key`` onto its chunk events. Enrichment is best-effort by contract —
a missing row, manifest, or S3 failure leaves the events unenriched, never
fails the read.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

_exec_repository: Any = None
_s3_client: Any = None


def _get_exec_repository():
    global _exec_repository  # noqa: PLW0603
    if _exec_repository is None:
        from infra.repositories import ExecutionRepository  # noqa: PLC0415

        table = os.environ.get("EXECUTIONS_TABLE_NAME") or os.environ.get("EXECUTIONS_TABLE", "")
        _exec_repository = ExecutionRepository(table)
    return _exec_repository


def _get_s3_client():
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


def _load_manifest(uri: str) -> dict[str, Any] | None:
    """Load a map-run manifest from its ``s3://bucket/key`` URI."""
    if not uri.startswith("s3://"):
        return None
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        return None
    resp = _get_s3_client().get_object(Bucket=bucket, Key=key)
    data = json.loads(resp["Body"].read())
    return data if isinstance(data, dict) else None


def _chunk_key_table(
    tenant_id: str,
    execution_id: str,
    event: dict[str, Any],
) -> dict[int, str] | None:
    """Resolve one map run's ``index → chunk_key`` table via its manifest.

    The chunk event's ``step_name`` is the same compiled state name the
    ingest used to resolve ``map_run_id`` from the step row, so the
    row lookup mirrors that bridge exactly.
    """
    step_name = str(event.get("step_name") or "")
    map_run_id = str(event.get("map_run_id") or "")
    epoch = int(event.get("redrive_epoch") or 0)
    if not step_name or not map_run_id:
        return None

    step = _get_exec_repository().get_step_execution(tenant_id, execution_id, step_name, epoch)
    if step is None or not step.map_manifest_uri:
        return None
    manifest = _load_manifest(step.map_manifest_uri)
    if manifest is None:
        return None
    # Identity guard: the manifest must belong to THIS map run — a redriven
    # or re-prepared row must never relabel another run's chunks.
    if str(manifest.get("map_run_id") or "") != map_run_id:
        return None
    return {
        int(chunk["index"]): str(chunk["chunk_key"])
        for chunk in manifest.get("chunks", [])
        if isinstance(chunk, dict) and "index" in chunk and "chunk_key" in chunk
    }


def enrich_map_chunk_keys(
    tenant_id: str,
    execution_id: str,
    events: list[dict[str, Any]],
) -> None:
    """Stamp ``chunk_key`` onto ``map.chunk.*`` events in place.

    One manifest load per distinct map run in the page (failures are
    negatively cached for the call). Non-chunk events and unresolvable runs
    are left untouched — the caller's page shape never changes.
    """
    tables: dict[str, dict[int, str] | None] = {}
    for event in events:
        if not str(event.get("event_type", "")).startswith("map.chunk."):
            continue
        if event.get("chunk_key"):
            continue
        map_run_id = str(event.get("map_run_id") or "")
        index = event.get("map_iteration_index")
        if not map_run_id or index is None:
            continue
        if map_run_id not in tables:
            try:
                tables[map_run_id] = _chunk_key_table(tenant_id, execution_id, event)
            except Exception:  # noqa: BLE001 — enrichment must never fail the read
                logger.warning(
                    "map-run chunk_key enrichment failed",
                    extra={"execution_id": execution_id, "map_run_id": map_run_id},
                )
                tables[map_run_id] = None
        table = tables[map_run_id]
        if table is None:
            continue
        chunk_key = table.get(int(index))
        if chunk_key is not None:
            event["chunk_key"] = chunk_key
