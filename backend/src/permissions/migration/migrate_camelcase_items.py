"""DynamoDB data migration: legacy camelCase permissions items -> snake_case.

Standalone CLI tool that rewrites the business attributes of every permissions
item (PERMISSION_SET metadata, TEAM_PS_ASSIGNMENT, RESOLVED_PERMISSIONS) from the
legacy camelCase shape to the snake_case storage contract the repo + models use.

Background: the default permission sets were originally seeded with camelCase
attributes (`id`, `tenantId`, `teamName`, `permissionSetId`, `sourcePermissionSets`…).
The seed handler later switched to snake_case, but seeding is idempotent on `PK`,
so the legacy rows were never rewritten — `GET /v1/permission-sets` then fails
`PermissionSet.model_validate` (`permission_set_id: Field required`, HTTP 400), and
`batch_get_resolved_permissions` / pre-token-gen lookups on `team_name` miss.

Structural keys (`PK`/`SK`/`GSI*`) and the `permissions` value are preserved, so each
item is rewritten in place with a single idempotent `put_item`.

Usage:
    python -m permissions.migration.migrate_camelcase_items --table-name <prefix>-dev-permissions
    python -m permissions.migration.migrate_camelcase_items --table-name <prefix>-dev-permissions --dry-run
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import time
from typing import Any

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

# Structural keys preserved verbatim (never case-converted).
_STRUCTURAL_KEYS = (
    {"PK", "SK"} | {f"GSI{i}PK" for i in range(1, 6)} | {f"GSI{i}SK" for i in range(1, 6)}
)

_CAMEL_BOUNDARY = re.compile(r"(?<!^)(?=[A-Z])")


def _camel_to_snake(key: str) -> str:
    """Convert a camelCase key to snake_case (idempotent for snake_case input)."""
    return _CAMEL_BOUNDARY.sub("_", key).lower()


def _is_permission_set(item: dict[str, Any]) -> bool:
    return item.get("type") == "PERMISSION_SET" or item.get("SK") == "METADATA"


def to_snake_case_item(item: dict[str, Any]) -> dict[str, Any]:
    """Rewrite legacy camelCase business attributes to snake_case.

    PERMISSION_SET items additionally map the legacy bare ``id`` to
    ``permission_set_id``. Idempotent; existing snake_case values are not
    clobbered by a stray camelCase duplicate.
    """
    is_ps = _is_permission_set(item)
    new_item: dict[str, Any] = {}
    for key, value in item.items():
        if key in _STRUCTURAL_KEYS:
            new_item[key] = value
        elif key == "id" and is_ps:
            new_item.setdefault("permission_set_id", value)
        else:
            new_item.setdefault(_camel_to_snake(key), value)
    return new_item


def _needs_migration(item: dict[str, Any]) -> bool:
    """Return True if any business key is still camelCase (or a PS bare ``id``)."""
    is_ps = _is_permission_set(item)
    for key in item:
        if key in _STRUCTURAL_KEYS:
            continue
        if key == "id" and is_ps:
            return True
        if _camel_to_snake(key) != key:
            return True
    return False


def _is_valid_permission_set(item: dict[str, Any]) -> bool:
    """Required snake_case fields for a converted PERMISSION_SET item."""
    return all(f in item for f in ("permission_set_id", "tenant_id", "name"))


# ---------------------------------------------------------------------------
# Exponential backoff helper
# ---------------------------------------------------------------------------

MAX_RETRIES = 5
BASE_DELAY = 0.1  # seconds


def _retry_with_backoff(fn: Any, *, max_retries: int = MAX_RETRIES) -> Any:
    """Execute *fn* with exponential backoff on throttling / transient errors."""
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            retryable = code in (
                "ProvisionedThroughputExceededException",
                "ThrottlingException",
                "InternalServerError",
                "ServiceUnavailable",
            )
            if not retryable or attempt == max_retries:
                raise
            delay = BASE_DELAY * (2**attempt)
            logger.warning(
                "Retryable error %s on attempt %d, sleeping %.2fs", code, attempt + 1, delay
            )
            time.sleep(delay)
    raise RuntimeError("Exceeded max retries")  # pragma: no cover


# ---------------------------------------------------------------------------
# Scan + migrate
# ---------------------------------------------------------------------------


def _scan_items(table: Any) -> list[dict[str, Any]]:
    """Scan the entire permissions table."""
    items: list[dict[str, Any]] = []
    scan_kwargs: dict[str, Any] = {}
    while True:
        response = _retry_with_backoff(lambda: table.scan(**scan_kwargs))
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        scan_kwargs["ExclusiveStartKey"] = last_key
    return items


def migrate(table: Any, *, dry_run: bool = False) -> dict[str, Any]:
    """Rewrite legacy camelCase permissions items to snake_case in place.

    Args:
        table: A boto3 DynamoDB Table resource.
        dry_run: If True, report affected items without writing.

    Returns:
        A report dict with keys: scanned, migrated, skipped, errors.
    """
    logger.info("Starting camelCase -> snake_case permissions migration dry_run=%s", dry_run)

    items = _scan_items(table)
    report: dict[str, Any] = {"scanned": len(items), "migrated": 0, "skipped": 0, "errors": []}

    for item in items:
        if not _needs_migration(item):
            report["skipped"] += 1
            continue

        new_item = to_snake_case_item(item)

        if _is_permission_set(item) and not _is_valid_permission_set(new_item):
            report["errors"].append(
                {
                    "item": item.get("PK"),
                    "error": "converted PERMISSION_SET missing required fields",
                }
            )
            continue

        if dry_run:
            report["migrated"] += 1
            logger.debug("Would rewrite PK=%s SK=%s", item.get("PK"), item.get("SK"))
            continue

        try:
            _retry_with_backoff(lambda ni=new_item: table.put_item(Item=ni))
            report["migrated"] += 1
            logger.debug("Rewrote PK=%s SK=%s", item.get("PK"), item.get("SK"))
        except Exception as exc:  # noqa: BLE001 — recorded per-item, migration continues
            report["errors"].append({"item": item.get("PK"), "error": str(exc)})

    logger.info(
        "Migration complete: scanned=%d migrated=%d skipped=%d errors=%d",
        report["scanned"],
        report["migrated"],
        report["skipped"],
        len(report["errors"]),
    )
    return report


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Migrate legacy camelCase permissions items to snake_case",
    )
    parser.add_argument("--table-name", required=True, help="DynamoDB table name")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Report affected items without writing",
    )
    parser.add_argument("--region", default=None, help="AWS region (defaults to boto3 default)")
    parser.add_argument(
        "--verbose", action="store_true", default=False, help="Enable debug logging"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    session_kwargs: dict[str, Any] = {}
    if args.region:
        session_kwargs["region_name"] = args.region

    dynamodb = boto3.resource("dynamodb", **session_kwargs)
    table = dynamodb.Table(args.table_name)

    report = migrate(table, dry_run=args.dry_run)

    print("\nMigration Report:")
    print(f"  Items scanned:  {report['scanned']}")
    print(f"  Items migrated: {report['migrated']}")
    print(f"  Items skipped:  {report['skipped']}")
    print(f"  Errors:         {len(report['errors'])}")

    if report["errors"]:
        print("\nErrors:")
        for err in report["errors"]:
            print(f"  PK={err['item']}: {err['error']}")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
