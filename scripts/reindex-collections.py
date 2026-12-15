#!/usr/bin/env python3
"""Rebuild the Collections indexes (collections and items) from the collections table.

Use it after a breaking mapping change (a new index name), or when a projection lost its
documents. It reads the table with a paged read, writes both indexes with the same external
versions as the stream indexer, and keeps a checkpoint so an interrupted run resumes.

The table has no tenant-ordered access path, so the tool reads the table once in pages and
keeps the rows of the tenants you list (see ``scripts/_collections_reindex.py``).
A page that holds none of your tenants still advances the checkpoint, so nothing restarts
from the head. Safe to run beside the live indexer and safe to run twice.

Dry run is the default; nothing is written without ``--apply``. Usage::

    python scripts/reindex-collections.py --profile <p> --prefix <resource-prefix> \\
        --env <environment> --endpoint <opensearch-endpoint> \\
        --tenant <tenant-id> [--tenant <tenant-id> ...] \\
        --checkpoint reindex-collections.json [--page-size 100] [--apply]

``--tenant`` is required, once per tenant (or ``--tenants-file`` with one id per line).
``--collections-index`` and ``--items-index`` default to the names in
``infra/constants/_services/opensearch.py``; pass the new names when filling a new index.
The identity that signs the OpenSearch calls needs write access to both indexes
(set ``OPENSEARCH_ROLE_ARN`` to assume a role, as the Lambda client layer does).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parents[1]
# ``infra`` here is the Collections service's package, not the CDK one, so the repo root
# is not on the path and the defaults below are literals (a test pins them to the constants).
for extra in (
    ROOT / "backend" / "src" / "collections",
    ROOT / "layers" / "opensearch-client" / "python",
):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

DEFAULT_COLLECTIONS_INDEX = "collections-v2-0001"
DEFAULT_ITEMS_INDEX = "collection-items-0001"


def _tenants(args: argparse.Namespace) -> list[str]:
    tenants = list(args.tenant or [])
    if args.tenants_file:
        tenants += [
            line.strip()
            for line in Path(args.tenants_file).read_text().splitlines()
            if line.strip()
        ]
    return sorted(set(tenants))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or "us-east-1",
    )
    ap.add_argument("--prefix", required=True, help="resource prefix")
    ap.add_argument("--env", required=True, help="environment")
    ap.add_argument("--endpoint", required=True, help="OpenSearch domain endpoint")
    ap.add_argument("--tenant", action="append", help="tenant id (repeatable)")
    ap.add_argument("--tenants-file", help="file with one tenant id per line")
    ap.add_argument("--checkpoint", help="resume file (JSON)")
    ap.add_argument("--page-size", type=int, default=100)
    ap.add_argument("--collections-index", default=DEFAULT_COLLECTIONS_INDEX)
    ap.add_argument("--items-index", default=DEFAULT_ITEMS_INDEX)
    ap.add_argument("--apply", action="store_true", help="write (default: report only)")
    args = ap.parse_args()

    tenants = _tenants(args)
    if not tenants:
        ap.error("at least one --tenant (or --tenants-file) is required")
    if not args.apply:
        print(
            f"dry run: would rebuild {args.collections_index} and {args.items_index} "
            f"for {len(tenants)} tenant(s) from {args.prefix}-{args.env}-collections"
        )
        return 0

    os.environ["AWS_PROFILE"] = args.profile
    os.environ["OPENSEARCH_ENDPOINT"] = args.endpoint
    os.environ["OPENSEARCH_REGION"] = args.region
    from _collections_reindex import reindex
    from infra.index_writer import IndexWriter
    from opensearch_client import get_client

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    writer = IndexWriter(get_client(), args.collections_index, args.items_index)
    state = reindex(
        session.client("dynamodb"),
        writer,
        table=f"{args.prefix}-{args.env}-collections",
        tenants=tenants,
        checkpoint_path=Path(args.checkpoint) if args.checkpoint else None,
        page_size=args.page_size,
        on_page=lambda s: print(
            f"page {s.pages}: {s.collections} collections, {s.items} items, "
            f"{s.orphans} orphan items, {s.skipped} rows skipped"
        ),
    )
    print(
        f"done: {state.collections} collections, {state.items} items, "
        f"{state.orphans} orphan items skipped"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
