#!/usr/bin/env python3
"""Query CLI for Lambda Layer versions.

This script queries DynamoDB for deployed layer versions and displays
them in a formatted table.

Usage:
    python query_layer_versions.py <layer_name> [--architecture <arch>] [--latest]

Examples:
    python query_layer_versions.py shared-utilities
    python query_layer_versions.py shared-utilities --architecture arm64
    python query_layer_versions.py shared-utilities --latest

"""

import argparse
import os
import sys
from dataclasses import dataclass

import boto3
from boto3.dynamodb.conditions import Key


@dataclass
class LayerVersionInfo:
    """Layer version information for display."""

    version: str
    architecture: str
    status: str
    layer_version_number: int
    timestamp: str
    zip_size_bytes: int


def list_layer_versions(
    table_name: str,
    layer_name: str,
    architecture: str | None = None,
) -> list[LayerVersionInfo]:
    """List all versions of a layer.

    Args:
        table_name: DynamoDB table name
        layer_name: Name of the layer
        architecture: Optional architecture filter

    Returns:
        List of LayerVersionInfo sorted by timestamp descending

    **Query Results Sorted by Timestamp**
    **Query Filters by Architecture**
    **Query Output Contains Required Fields**
    """
    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    # Query by layer name
    response = table.query(
        KeyConditionExpression=Key("PK").eq(f"LAYER#{layer_name}")
        & Key("SK").begins_with("VERSION#"),
    )

    items = response.get("Items", [])

    # Filter by architecture if specified
    if architecture:
        items = [i for i in items if i.get("architecture") == architecture]

    # Convert to LayerVersionInfo
    versions = []
    for item in items:
        versions.append(
            LayerVersionInfo(
                version=item.get("version", ""),
                architecture=item.get("architecture", ""),
                status=item.get("status", ""),
                layer_version_number=item.get("layer_version_number", 0),
                timestamp=item.get("timestamp", ""),
                zip_size_bytes=item.get("zip_size_bytes", 0),
            )
        )

    # Sort by timestamp descending (most recent first)
    versions.sort(key=lambda x: x.timestamp, reverse=True)

    return versions


def get_latest_version(
    table_name: str,
    layer_name: str,
    architecture: str,
) -> LayerVersionInfo | None:
    """Get the latest ACTIVE version of a layer.

    Args:
        table_name: DynamoDB table name
        layer_name: Name of the layer
        architecture: Target architecture

    Returns:
        Latest ACTIVE LayerVersionInfo or None

    **Latest Query Returns Only Active**
    """
    versions = list_layer_versions(table_name, layer_name, architecture)

    # Filter to only ACTIVE versions
    active_versions = [v for v in versions if v.status == "ACTIVE"]

    if active_versions:
        return active_versions[0]  # Already sorted by timestamp desc

    return None


def format_size(size_bytes: int) -> str:
    """Format size in human-readable format."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes / (1024 * 1024):.1f} MB"


def print_versions_table(versions: list[LayerVersionInfo]) -> None:
    """Print versions in a formatted table."""
    if not versions:
        print("No versions found.")
        return

    # Header
    print(
        f"{'Version':<12} {'Arch':<10} {'Status':<12} {'Lambda Ver':<12} {'Built At':<24} {'Size':<10}"
    )
    print("-" * 80)

    # Rows
    for v in versions:
        print(
            f"{v.version:<12} "
            f"{v.architecture:<10} "
            f"{v.status:<12} "
            f"{v.layer_version_number:<12} "
            f"{v.timestamp:<24} "
            f"{format_size(v.zip_size_bytes):<10}"
        )


def _resolve_table_name() -> str | None:
    """Resolve the layer-registry table name dynamically (no hardcoded fallback).

    Order: $LAYER_TABLE, else ``{RESOURCE_PREFIX}-{ENVIRONMENT}-layer-registry``
    (matching ``ResourceNames.table_name('layer-registry', ...)`` in
    ``infra/constructs/compute/layer_storage.py``), else ``None``.
    """
    layer_table = os.environ.get("LAYER_TABLE")
    if layer_table:
        return layer_table
    resource_prefix = os.environ.get("RESOURCE_PREFIX")
    environment = os.environ.get("ENVIRONMENT")
    if resource_prefix and environment:
        return f"{resource_prefix}-{environment}-layer-registry"
    return None


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(description="Query Lambda Layer versions from DynamoDB")
    parser.add_argument("layer_name", help="Name of the layer to query")
    parser.add_argument(
        "--architecture",
        "-a",
        choices=["x86_64", "arm64"],
        help="Filter by architecture",
    )
    parser.add_argument(
        "--latest",
        "-l",
        action="store_true",
        help="Show only the latest ACTIVE version",
    )
    parser.add_argument(
        "--table",
        "-t",
        default=None,
        help=(
            "DynamoDB table name. Defaults to $LAYER_TABLE, or "
            "{RESOURCE_PREFIX}-{ENVIRONMENT}-layer-registry when both env vars "
            "are set. There is no hardcoded fallback."
        ),
    )

    args = parser.parse_args()

    if not args.table:
        args.table = _resolve_table_name()
        if not args.table:
            parser.error(
                "could not resolve the layer-registry table name. Pass --table, "
                "set LAYER_TABLE, or set both RESOURCE_PREFIX and ENVIRONMENT "
                "(table pattern: {RESOURCE_PREFIX}-{ENVIRONMENT}-layer-registry)."
            )

    print(f"Querying layer: {args.layer_name}")
    if args.architecture:
        print(f"Architecture filter: {args.architecture}")
    print(f"Table: {args.table}")
    print()

    try:
        if args.latest:
            if not args.architecture:
                print("Error: --architecture is required with --latest")
                sys.exit(1)

            version = get_latest_version(args.table, args.layer_name, args.architecture)
            if version:
                print_versions_table([version])
            else:
                print(f"No ACTIVE version found for {args.layer_name} ({args.architecture})")
        else:
            versions = list_layer_versions(args.table, args.layer_name, args.architecture)
            print_versions_table(versions)

    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
