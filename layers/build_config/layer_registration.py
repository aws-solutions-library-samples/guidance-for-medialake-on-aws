"""Layer Registration utilities.

This module provides functions for registering Lambda layers
and managing layer metadata in DynamoDB.

"""

import time
from dataclasses import dataclass
from typing import Literal

import boto3
from dynamodb_keys import generate_gsi1_keys, generate_version_keys


@dataclass
class LayerVersion:
    """Represents a deployed layer version."""

    layer_name: str
    version: str
    architecture: str
    layer_arn: str
    layer_version_number: int
    s3_key: str
    build_hash: str
    timestamp: str
    status: str
    zip_size_bytes: int
    compatible_runtimes: list[str]


def deprecate_layer_version(
    table_name: str,
    layer_name: str,
    version: str,
    architecture: str,
) -> None:
    """Deprecate a layer version by updating its status.

    Updates the status field to DEPRECATED while preserving all other fields.

    Args:
        table_name: DynamoDB table name
        layer_name: Name of the layer
        version: Semantic version string
        architecture: Target architecture

    **Status Update on Deprecation**
    """
    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    pk, sk = generate_version_keys(layer_name, version, architecture)

    table.update_item(
        Key={"PK": pk, "SK": sk},
        UpdateExpression="SET #status = :status, deprecated_at = :deprecated_at",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={
            ":status": "DEPRECATED",
            ":deprecated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    )

    print(f"Deprecated layer {layer_name} v{version} ({architecture})")


def register_layer_version(
    table_name: str,
    layer_name: str,
    version: str,
    architecture: str,
    layer_arn: str,
    layer_version_number: int,
    s3_key: str,
    s3_bucket: str,
    build_hash: str,
    zip_size_bytes: int,
    compatible_runtimes: list[str] | None = None,
) -> None:
    """Register a layer version in DynamoDB.

    Args:
        table_name: DynamoDB table name
        layer_name: Name of the layer
        version: Semantic version string
        architecture: Target architecture
        layer_arn: ARN of the published layer version
        layer_version_number: Lambda layer version number
        s3_key: S3 key of the layer artifact
        s3_bucket: S3 bucket name
        build_hash: Hash of the layer definition
        zip_size_bytes: Size of the layer ZIP in bytes
        compatible_runtimes: List of compatible Python runtimes

    **Layer Registration Stores ARN**
    """
    if compatible_runtimes is None:
        compatible_runtimes = ["python3.13"]

    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    pk, sk = generate_version_keys(layer_name, version, architecture)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    gsi1pk, gsi1sk = generate_gsi1_keys(architecture, timestamp)

    table.put_item(
        Item={
            "PK": pk,
            "SK": sk,
            "layer_name": layer_name,
            "version": version,
            "architecture": architecture,
            "layer_arn": layer_arn,
            "layer_version_number": layer_version_number,
            "s3_key": s3_key,
            "s3_bucket": s3_bucket,
            "build_hash": build_hash,
            "zip_size_bytes": zip_size_bytes,
            "compatible_runtimes": compatible_runtimes,
            "timestamp": timestamp,
            "status": "ACTIVE",
            "GSI1PK": gsi1pk,
            "GSI1SK": gsi1sk,
        }
    )

    print(f"Registered layer {layer_name} v{version} ({architecture})")
    print(f"  ARN: {layer_arn}")
    print(f"  Version: {layer_version_number}")


def publish_layer_version(
    layer_name: str,
    s3_bucket: str,
    s3_key: str,
    architecture: Literal["x86_64", "arm64"],
    compatible_runtimes: list[str] | None = None,
    description: str | None = None,
    region: str | None = None,
) -> tuple[str, int]:
    """Publish a Lambda layer version.

    Args:
        layer_name: Name of the layer
        s3_bucket: S3 bucket containing the layer artifact
        s3_key: S3 key of the layer artifact
        architecture: Target architecture
        compatible_runtimes: List of compatible runtimes
        description: Layer description
        region: AWS region

    Returns:
        Tuple of (layer_arn, layer_version_number)

    **Architecture Matching on Publish**
    """
    if compatible_runtimes is None:
        compatible_runtimes = ["python3.13"]

    if description is None:
        description = f"Lambda layer {layer_name} ({architecture})"

    lambda_client = boto3.client("lambda", region_name=region)

    response = lambda_client.publish_layer_version(
        LayerName=layer_name,
        Description=description,
        Content={
            "S3Bucket": s3_bucket,
            "S3Key": s3_key,
        },
        CompatibleRuntimes=compatible_runtimes,
        CompatibleArchitectures=[architecture],
    )

    layer_arn = response["LayerVersionArn"]
    layer_version_number = response["Version"]

    print(f"Published layer version: {layer_arn}")
    print(f"  Version number: {layer_version_number}")
    print(f"  Architecture: {architecture}")

    return layer_arn, layer_version_number
