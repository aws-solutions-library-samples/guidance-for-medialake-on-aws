"""S3 key generation utilities for Lambda Layers.

This module provides functions to generate S3 keys for layer artifacts
following the standard path pattern.
"""


def generate_s3_key(layer_name: str, version: str, architecture: str) -> str:
    """Generate S3 key for layer artifact.

    Args:
        layer_name: Name of the layer
        version: Semantic version string (e.g., "1.2.3")
        architecture: Target architecture (x86_64 or arm64)

    Returns:
        S3 key in format: layers/{layer_name}/{version}/{architecture}/layer.zip

    **S3 Path Generation**
    """
    return f"layers/{layer_name}/{version}/{architecture}/layer.zip"


def parse_s3_key(s3_key: str) -> tuple[str, str, str]:
    """Parse layer name, version, and architecture from S3 key.

    Args:
        s3_key: S3 key in format layers/{layer_name}/{version}/{architecture}/layer.zip

    Returns:
        Tuple of (layer_name, version, architecture)

    Raises:
        ValueError: If key doesn't match expected format
    """
    parts = s3_key.split("/")
    if len(parts) != 5 or parts[0] != "layers" or parts[4] != "layer.zip":
        raise ValueError(f"Invalid S3 key format: {s3_key}")

    return parts[1], parts[2], parts[3]
