"""Change Detection Lambda handler.

This Lambda function detects which layers have changed by comparing
computed hashes with stored hashes in DynamoDB.

"""

import json
import os
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from dynamodb_keys import generate_cache_keys
from hash_layers import (
    compute_domain_layer_hash,
    compute_layer_hash,
    domain_name_from_layer,
    is_domain_layer,
    should_rebuild_layer,
)


def handler(event: dict, context) -> dict:
    """Lambda handler for change detection.

    Computes hashes for all layers and compares with stored hashes
    to identify which layers need to be rebuilt.

    Args:
        event: Lambda event (contains source artifact location)
        context: Lambda context

    Returns:
        Dictionary with changed_layers list
    """
    # Get environment variables
    table_name = os.environ.get("LAYER_TABLE")
    layer_names = os.environ.get("LAYER_NAMES", "").split(",")
    # Use Lambda's designated temp directory for security
    workspace_root = os.environ.get("WORKSPACE_ROOT", "/tmp/source")  # nosec B108

    if not table_name:
        raise ValueError("LAYER_TABLE environment variable is required")

    if not layer_names or layer_names == [""]:
        raise ValueError("LAYER_NAMES environment variable is required")

    print(f"Checking layers: {layer_names}")
    print(f"Workspace root: {workspace_root}")

    # Initialize DynamoDB
    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    changed_layers = []
    architectures = ["x86_64", "arm64"]

    for layer_name in layer_names:
        layer_path = Path(workspace_root) / layer_name
        lock_file_path = Path(workspace_root) / "uv.lock"

        try:
            # Compute current hash — dispatch based on layer type
            if is_domain_layer(layer_name):
                domain_name = domain_name_from_layer(layer_name)
                domain_source_path = Path(workspace_root) / "backend" / "src" / domain_name
                computed_hash = compute_domain_layer_hash(
                    layer_path, domain_source_path, lock_file_path
                )
            else:
                computed_hash = compute_layer_hash(layer_path, lock_file_path)
            print(f"Layer {layer_name}: computed hash = {computed_hash}")

            # Check if rebuild needed for any architecture
            needs_rebuild = False
            for arch in architectures:
                pk, sk = generate_cache_keys(layer_name, arch)

                try:
                    response = table.get_item(Key={"PK": pk, "SK": sk})
                    stored_hash = response.get("Item", {}).get("hash")
                except ClientError as e:
                    print(f"Error reading cache for {layer_name}/{arch}: {e}")
                    stored_hash = None

                if should_rebuild_layer(computed_hash, stored_hash):
                    print(f"  {arch}: rebuild needed (stored={stored_hash})")
                    needs_rebuild = True
                else:
                    print(f"  {arch}: up to date")

            if needs_rebuild:
                changed_layers.append(layer_name)

        except FileNotFoundError as e:
            print(f"Layer {layer_name}: files not found - {e}")
            changed_layers.append(layer_name)

    print(f"Changed layers: {changed_layers}")

    return {
        "statusCode": 200,
        "body": json.dumps(
            {
                "changed_layers": changed_layers,
                "total_layers": len(layer_names),
                "changed_count": len(changed_layers),
            }
        ),
    }


def store_hash_after_build(
    table_name: str,
    layer_name: str,
    architecture: str,
    hash_value: str,
    ttl_days: int = 90,
) -> None:
    """Store hash in DynamoDB after successful build.

    Args:
        table_name: DynamoDB table name
        layer_name: Name of the layer
        architecture: Target architecture
        hash_value: Computed hash value
        ttl_days: TTL in days for cache expiry

    **Hash Storage After Build**
    """
    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    pk, sk = generate_cache_keys(layer_name, architecture)
    ttl_expiry = int(time.time()) + (ttl_days * 24 * 60 * 60)

    table.put_item(
        Item={
            "PK": pk,
            "SK": sk,
            "layer_name": layer_name,
            "architecture": architecture,
            "hash": hash_value,
            "ttl_expiry": ttl_expiry,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    )

    print(f"Stored hash for {layer_name}/{architecture}: {hash_value}")


def check_pipeline_node_changes(
    workspace_root: str | Path,
    nodes: list[dict],
    ssm_prefix: str,
    region: str | None = None,
) -> list[dict]:
    """Return pipeline-node entries whose source has changed.

    Hashes each ``extensions/nodes/{id}/{version}/src/`` directory, reads
    the previously-stored hash from SSM under
    ``{ssm_prefix}/pipeline-nodes/{node_id}/{version}/source-hash``, and
    returns the subset of ``nodes`` whose hash differs (or which have no
    stored hash yet).

    This is the Python counterpart to the shell-level change detection
    performed inside ``buildspec-pipeline-nodes.yml``. It is intended as
    a preflight step that can run outside CodeBuild (e.g. in a Lambda
    invoked by the CDK pipeline) to decide whether the build stage
    should be triggered at all.

    Args:
        workspace_root: Repository root (the ``source_path`` values in
            each node entry are resolved relative to this path).
        nodes: The derived node build entries (``node_registry.derive_build_entries``).
            Each entry must contain ``node_id``, ``version``, ``source_path``.
        ssm_prefix: The fully-qualified SSM path prefix used by the
            buildspec (e.g. ``/medialake-dev``).
        region: Optional AWS region for the SSM client (defaults to the
            boto3 default resolution chain).

    Returns:
        The subset of ``nodes`` that require a rebuild. Order is preserved.

    Rebuilds skip when source is unchanged.
    """
    from hash_layers import compute_pipeline_node_hash  # local import keeps module light

    workspace_root = Path(workspace_root)
    ssm_client = boto3.client("ssm", region_name=region) if region else boto3.client("ssm")

    changed: list[dict] = []
    for entry in nodes:
        node_id = entry["node_id"]
        version = entry["version"]
        src = workspace_root / entry["source_path"]

        try:
            computed = compute_pipeline_node_hash(src)
        except FileNotFoundError:
            # Missing src/ → always treated as "changed" so the build surfaces
            # the gap loudly rather than silently skipping.
            print(f"Pipeline node {node_id}@{version}: src directory missing — marked changed")
            changed.append(entry)
            continue

        param_name = f"{ssm_prefix}/pipeline-nodes/{node_id}/{version}/source-hash"
        try:
            response = ssm_client.get_parameter(Name=param_name)
            stored = response.get("Parameter", {}).get("Value", "")
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "ParameterNotFound":
                stored = ""
            else:
                print(
                    f"Pipeline node {node_id}@{version}: SSM read failed ({code}) — marking changed"
                )
                changed.append(entry)
                continue

        if computed != stored:
            print(f"Pipeline node {node_id}@{version}: changed (stored={stored or 'none'})")
            changed.append(entry)
        else:
            print(f"Pipeline node {node_id}@{version}: up to date ({computed})")

    return changed
