"""DynamoDB key generation utilities for Lambda Layers.

This module provides functions to generate partition keys (PK) and sort keys (SK)
for the single-table DynamoDB design used by the Lambda Layers framework.

Entity Types:
- VERSION: Layer version metadata (PK=LAYER#{name}, SK=VERSION#{version}#{arch})
- CACHE: Build cache hashes (PK=LAYER#{name}, SK=CACHE#{arch})
- LAMBDA: Layer-to-Lambda mappings (PK=LAYER#{name}, SK=LAMBDA#{func})

GSI1 (Architecture Index):
- GSI1PK=ARCH#{architecture}, GSI1SK=TIMESTAMP#{iso_timestamp}
"""


def generate_version_keys(
    layer_name: str,
    version: str,
    architecture: str,
) -> tuple[str, str]:
    """Generate PK/SK for layer version entity.

    Args:
        layer_name: Name of the layer
        version: Semantic version string (e.g., "1.2.3")
        architecture: Target architecture (x86_64 or arm64)

    Returns:
        Tuple of (PK, SK) where:
        - PK = LAYER#{layer_name}
        - SK = VERSION#{version}#{architecture}

    **DynamoDB Version Key Generation**
    """
    pk = f"LAYER#{layer_name}"
    sk = f"VERSION#{version}#{architecture}"
    return pk, sk


def generate_cache_keys(layer_name: str, architecture: str) -> tuple[str, str]:
    """Generate PK/SK for build cache entity.

    Args:
        layer_name: Name of the layer
        architecture: Target architecture (x86_64 or arm64)

    Returns:
        Tuple of (PK, SK) where:
        - PK = LAYER#{layer_name}
        - SK = CACHE#{architecture}

    **DynamoDB Cache Key Generation**
    """
    pk = f"LAYER#{layer_name}"
    sk = f"CACHE#{architecture}"
    return pk, sk


def generate_lambda_mapping_keys(
    layer_name: str,
    function_name: str,
) -> tuple[str, str]:
    """Generate PK/SK for layer-to-lambda mapping entity.

    Args:
        layer_name: Name of the layer
        function_name: Name of the Lambda function

    Returns:
        Tuple of (PK, SK) where:
        - PK = LAYER#{layer_name}
        - SK = LAMBDA#{function_name}

    **DynamoDB Lambda Mapping Key Generation**
    """
    pk = f"LAYER#{layer_name}"
    sk = f"LAMBDA#{function_name}"
    return pk, sk


def generate_gsi1_keys(architecture: str, timestamp: str) -> tuple[str, str]:
    """Generate GSI1PK/GSI1SK for architecture index.

    Args:
        architecture: Target architecture (x86_64 or arm64)
        timestamp: ISO 8601 timestamp string

    Returns:
        Tuple of (GSI1PK, GSI1SK) where:
        - GSI1PK = ARCH#{architecture}
        - GSI1SK = TIMESTAMP#{timestamp}

    **DynamoDB GSI Key Generation**
    """
    gsi1pk = f"ARCH#{architecture}"
    gsi1sk = f"TIMESTAMP#{timestamp}"
    return gsi1pk, gsi1sk


def parse_version_keys(pk: str, sk: str) -> tuple[str, str, str]:
    """Parse layer name, version, and architecture from version entity keys.

    Args:
        pk: Partition key (LAYER#{layer_name})
        sk: Sort key (VERSION#{version}#{architecture})

    Returns:
        Tuple of (layer_name, version, architecture)

    Raises:
        ValueError: If keys don't match expected format
    """
    if not pk.startswith("LAYER#"):
        raise ValueError(f"Invalid PK format: {pk}")
    if not sk.startswith("VERSION#"):
        raise ValueError(f"Invalid SK format: {sk}")

    layer_name = pk[6:]  # Remove "LAYER#"
    sk_parts = sk[8:].rsplit("#", 1)  # Remove "VERSION#" and split on last #
    if len(sk_parts) != 2:
        raise ValueError(f"Invalid SK format: {sk}")

    version, architecture = sk_parts
    return layer_name, version, architecture


def parse_cache_keys(pk: str, sk: str) -> tuple[str, str]:
    """Parse layer name and architecture from cache entity keys.

    Args:
        pk: Partition key (LAYER#{layer_name})
        sk: Sort key (CACHE#{architecture})

    Returns:
        Tuple of (layer_name, architecture)

    Raises:
        ValueError: If keys don't match expected format
    """
    if not pk.startswith("LAYER#"):
        raise ValueError(f"Invalid PK format: {pk}")
    if not sk.startswith("CACHE#"):
        raise ValueError(f"Invalid SK format: {sk}")

    layer_name = pk[6:]  # Remove "LAYER#"
    architecture = sk[6:]  # Remove "CACHE#"
    return layer_name, architecture
