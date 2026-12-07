"""Mirror a tenant's viewing proxies into the knowledge base's source prefix.

WHY A MIRROR AT ALL
-------------------
The managed S3 connector filters by key PREFIX only — in live testing (us-east-1,
2026-09-17) neither ``inclusionPatterns`` nor ``exclusionPatterns`` had any effect,
and ``mediaExtractionConfiguration`` is refused for Marengo. Every file of a
representation shares one prefix in the Derived bucket (``…/representations/{rep}/v1/``
holds the proxy AND its thumbnail tiles, sprites and sidecars), so a prefix filter over
``tenant/{id}/`` ingests everything: 3,268 thumbnail JPGs were embedded before the job
was stopped, each a paid Marengo invocation. The only reliable filter is the key
layout, so the platform writes exactly the proxies to a prefix that holds nothing else
and points the knowledge base there.

WHAT IT COSTS
-------------
S3 storage for one extra copy of each proxy (proxies are the SMALL renditions) and a
LIST of the tenant's prefix per sync. Copies are server-side (``CopyObject``), so no
bytes transit the Lambda, and unchanged objects are skipped by ETag.

WHAT IT DOES
------------
``mirror_tenant_proxies`` lists ``tenant/{tenant}/`` in Derived, selects
``proxy.mp4|mp3|webp`` (images only when the provider includes them), copies each into
``kb-source/{tenant}/assets/{asset}/representations/{rep}/{filename}`` in the
supplemental bucket unless an identical copy is already there, and deletes mirror
objects whose source is gone — so the knowledge base's ``dataDeletionPolicy: DELETE``
drops them on the next sync.

"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from infra.bedrock_kb_gateway import PROXY_FILENAMES, kb_source_key, kb_source_prefix

logger = Logger(child=True)

#: Concurrent server-side copies. S3 sustains far more, but each thread holds a boto3
#: call open for as long as one proxy takes to copy, and past this the Lambda's own
#: connection pool becomes the limit rather than S3.
_COPY_WORKERS = 16

#: How long a single mirror pass may spend copying before it hands the rest to the next
#: attempt. Well inside the worker's 300 s timeout, leaving room for the two LISTs that
#: precede the copies and the ingestion call that follows a complete one.
DEFAULT_COPY_BUDGET_SECONDS = 200.0

#: ``tenant/{t}/assets/{asset}/representations/{rep}/v{n}/{filename}``
_DERIVED_KEY = re.compile(
    r"^tenant/(?P<tenant>[^/]+)/assets/(?P<asset>[^/]+)/representations/(?P<rep>[^/]+)/v\d+/(?P<file>[^/]+)$"
)


@dataclass(frozen=True)
class MirrorResult:
    scanned: int
    copied: int
    unchanged: int
    deleted: int
    selected: int
    #: Proxies still to copy when the time budget ran out. Zero means the mirror is
    #: complete and the knowledge base may be synced against it; anything else means the
    #: caller should run another pass BEFORE starting a sync, or the job would index a
    #: corpus with holes in it and report success.
    remaining: int = 0

    @property
    def complete(self) -> bool:
        return self.remaining == 0

    def as_dict(self) -> dict[str, int]:
        return self.__dict__.copy()


def _wanted_filenames(*, include_images: bool) -> frozenset[str]:
    names = {PROXY_FILENAMES["video"], PROXY_FILENAMES["audio"]}
    if include_images:
        names.add(PROXY_FILENAMES["image"])
    return frozenset(names)


def _list(s3: Any, bucket: str, prefix: str) -> dict[str, str]:
    """``{key: etag}`` under ``prefix``."""
    out: dict[str, str] = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []) or []:
            out[obj["Key"]] = obj.get("ETag", "")
    return out


def mirror_tenant_proxies(
    *,
    tenant_id: str,
    source_bucket: str,
    target_bucket: str,
    include_images: bool,
    s3: Any | None = None,
    budget_seconds: float = DEFAULT_COPY_BUDGET_SECONDS,
    live_asset_ids: set[str] | None = None,
    liveness: Callable[[set[str]], set[str] | None] | None = None,
) -> MirrorResult:
    """Bring the knowledge base's source prefix into line with the tenant's live proxies.

    ``live_asset_ids``, when given, is the set of assets that still EXIST. A proxy in
    Derived whose asset is absent from it is not mirrored — and an existing mirror copy of
    it is treated as stale and removed — so a purged asset stops being embedded and billed.
    Derived objects are not removed when an asset is permanently deleted (no worker
    consumes ``AssetPermanentlyDeleted`` to do it, and the bucket policy denies deletes to
    everything but platform roles), so without this every purged asset's proxies were
    re-copied and re-embedded on every sync: 76 objects for 38 purged programmes on a test deployment.
    ``None`` keeps the old behaviour of trusting the key layout alone.

    ``liveness`` is the same question asked lazily: it is called ONCE with the asset ids
    that actually have wanted proxies in Derived and returns the live subset (or ``None``
    for unknown). Preferred over ``live_asset_ids`` because it bounds the read to the
    candidates, rather than asking the caller to enumerate a whole tenant.
    """
    s3 = s3 or boto3.client("s3")
    wanted = _wanted_filenames(include_images=include_images)

    source = _list(s3, source_bucket, f"tenant/{tenant_id}/")
    mirror_prefix = kb_source_prefix(tenant_id)
    existing = _list(s3, target_bucket, mirror_prefix)

    candidates = []
    for key, etag in source.items():
        m = _DERIVED_KEY.match(key)
        if m is None or m.group("file") not in wanted:
            continue
        candidates.append((key, etag, m))
    if live_asset_ids is None and liveness is not None:
        live_asset_ids = liveness({m.group("asset") for _k, _e, m in candidates})

    desired: dict[str, tuple[str, str]] = {}  # mirror key -> (source key, etag)
    for key, etag, m in candidates:
        if live_asset_ids is not None and m.group("asset") not in live_asset_ids:
            continue
        desired[kb_source_key(tenant_id, m.group("asset"), m.group("rep"), m.group("file"))] = (
            key,
            etag,
        )

    copied = unchanged = 0
    pending: list[tuple[str, str]] = []
    for mirror_key, (src_key, etag) in desired.items():
        if existing.get(mirror_key) == etag and etag:
            unchanged += 1
            continue
        pending.append((mirror_key, src_key))

    # PARALLEL, and BOUNDED BY TIME.
    #
    # With broadcast-length proxies (700–900 MB each), a sequential loop inside a 300 s
    # Lambda times out: each `CopyObject` of a proxy that size takes tens of seconds
    # server-side, so the function timed out after
    # two or three of them, the message returned to the queue, and the next attempt
    # re-listed the whole tenant prefix and copied two more before dying again. It made
    # progress — the ETag skip means a copy is never repeated — but at a crawl, and the
    # ingestion job that runs AFTER the mirror never started. Three timeouts in a row,
    # and a provider that read `ready` throughout.
    #
    # Copies are server-side and independent, so they parallelise cleanly. The deadline
    # is what turns a timeout into a clean partial result: once the budget is spent the
    # remaining keys are left for the NEXT attempt, which the caller schedules by
    # reporting `remaining > 0`, instead of the runtime killing the function mid-copy and
    # discarding the accounting with it.
    remaining = 0
    if pending:
        deadline = time.monotonic() + max(budget_seconds, 1.0)

        def _copy(item: tuple[str, str]) -> bool:
            mirror_key, src_key = item
            if time.monotonic() >= deadline:
                return False
            s3.copy_object(
                Bucket=target_bucket,
                Key=mirror_key,
                CopySource={"Bucket": source_bucket, "Key": src_key},
                MetadataDirective="COPY",
            )
            return True

        with ThreadPoolExecutor(max_workers=_COPY_WORKERS, thread_name_prefix="kb-mirror") as pool:
            outcomes = list(pool.map(_copy, pending))
        copied = sum(1 for done in outcomes if done)
        remaining = len(pending) - copied

    # Stale objects are removed only once every desired copy is in place. `desired` is
    # complete regardless, so the set is correct either way — but deleting while copies
    # are still outstanding would leave the ingestion job a window in which the prefix is
    # neither the old corpus nor the new one.
    stale = [k for k in existing if k not in desired] if remaining == 0 else []
    for i in range(0, len(stale), 1000):
        s3.delete_objects(
            Bucket=target_bucket,
            Delete={"Objects": [{"Key": k} for k in stale[i : i + 1000]], "Quiet": True},
        )

    result = MirrorResult(
        scanned=len(source),
        selected=len(desired),
        copied=copied,
        unchanged=unchanged,
        deleted=len(stale),
        remaining=remaining,
    )
    logger.info(
        "Mirrored tenant proxies for the knowledge base",
        extra={"tenant_id": tenant_id, **result.as_dict()},
    )
    return result


__all__ = ["DEFAULT_COPY_BUDGET_SECONDS", "MirrorResult", "mirror_tenant_proxies"]
