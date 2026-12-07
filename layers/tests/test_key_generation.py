"""Property tests for DynamoDB key generation.

Tests Properties 7, 8, 9, 10, 11 from the design document.
"""

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).parent.parent / "build_config"))

from dynamodb_keys import (
    generate_cache_keys,
    generate_gsi1_keys,
    generate_lambda_mapping_keys,
    generate_version_keys,
)
from s3_keys import generate_s3_key

# Strategy for valid layer names
layer_name_strategy = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(
        whitelist_categories=("Ll", "Lu", "Nd"),
        whitelist_characters="-_",
    ),
).filter(lambda x: x[0].isalpha() and not x.endswith("-") and "--" not in x)

# Strategy for valid version strings
version_strategy = st.from_regex(r"[0-9]+\.[0-9]+\.[0-9]+", fullmatch=True)

# Strategy for architecture
architecture_strategy = st.sampled_from(["x86_64", "arm64"])

# Strategy for function names
function_name_strategy = st.text(
    min_size=1,
    max_size=64,
    alphabet=st.characters(
        whitelist_categories=("Ll", "Lu", "Nd"),
        whitelist_characters="-_",
    ),
).filter(lambda x: x[0].isalpha())

# Strategy for ISO timestamps
timestamp_strategy = st.from_regex(
    r"20[0-9]{2}-[01][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z",
    fullmatch=True,
)


class TestS3PathGeneration:
    """Tests for S3 Path Generation."""

    # **S3 Path Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        version=version_strategy,
        architecture=architecture_strategy,
    )
    def test_s3_path_format(
        self,
        layer_name: str,
        version: str,
        architecture: str,
    ):
        """S3 path follows expected pattern."""
        key = generate_s3_key(layer_name, version, architecture)
        expected = f"layers/{layer_name}/{version}/{architecture}/layer.zip"
        assert key == expected

    # **S3 Path Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        version=version_strategy,
        architecture=architecture_strategy,
    )
    def test_s3_path_starts_with_layers(
        self,
        layer_name: str,
        version: str,
        architecture: str,
    ):
        """S3 path always starts with 'layers/'."""
        key = generate_s3_key(layer_name, version, architecture)
        assert key.startswith("layers/")

    # **S3 Path Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        version=version_strategy,
        architecture=architecture_strategy,
    )
    def test_s3_path_ends_with_layer_zip(
        self,
        layer_name: str,
        version: str,
        architecture: str,
    ):
        """S3 path always ends with 'layer.zip'."""
        key = generate_s3_key(layer_name, version, architecture)
        assert key.endswith("/layer.zip")


class TestDynamoDBVersionKeyGeneration:
    """Tests for DynamoDB Version Key Generation."""

    # **DynamoDB Version Key Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        version=version_strategy,
        architecture=architecture_strategy,
    )
    def test_version_key_format(
        self,
        layer_name: str,
        version: str,
        architecture: str,
    ):
        """Version keys follow expected pattern."""
        pk, sk = generate_version_keys(layer_name, version, architecture)
        assert pk == f"LAYER#{layer_name}"
        assert sk == f"VERSION#{version}#{architecture}"

    # **DynamoDB Version Key Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        version=version_strategy,
        architecture=architecture_strategy,
    )
    def test_version_pk_starts_with_layer(
        self,
        layer_name: str,
        version: str,
        architecture: str,
    ):
        """Version PK always starts with 'LAYER#'."""
        pk, _ = generate_version_keys(layer_name, version, architecture)
        assert pk.startswith("LAYER#")

    # **DynamoDB Version Key Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        version=version_strategy,
        architecture=architecture_strategy,
    )
    def test_version_sk_starts_with_version(
        self,
        layer_name: str,
        version: str,
        architecture: str,
    ):
        """Version SK always starts with 'VERSION#'."""
        _, sk = generate_version_keys(layer_name, version, architecture)
        assert sk.startswith("VERSION#")


class TestDynamoDBCacheKeyGeneration:
    """Tests for DynamoDB Cache Key Generation."""

    # **DynamoDB Cache Key Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        architecture=architecture_strategy,
    )
    def test_cache_key_format(self, layer_name: str, architecture: str):
        """Cache keys follow expected pattern."""
        pk, sk = generate_cache_keys(layer_name, architecture)
        assert pk == f"LAYER#{layer_name}"
        assert sk == f"CACHE#{architecture}"

    # **DynamoDB Cache Key Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        architecture=architecture_strategy,
    )
    def test_cache_sk_starts_with_cache(self, layer_name: str, architecture: str):
        """Cache SK always starts with 'CACHE#'."""
        _, sk = generate_cache_keys(layer_name, architecture)
        assert sk.startswith("CACHE#")


class TestDynamoDBLambdaMappingKeyGeneration:
    """Tests for DynamoDB Lambda Mapping Key Generation."""

    # **DynamoDB Lambda Mapping Key Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        function_name=function_name_strategy,
    )
    def test_lambda_mapping_key_format(self, layer_name: str, function_name: str):
        """Lambda mapping keys follow expected pattern."""
        pk, sk = generate_lambda_mapping_keys(layer_name, function_name)
        assert pk == f"LAYER#{layer_name}"
        assert sk == f"LAMBDA#{function_name}"

    # **DynamoDB Lambda Mapping Key Generation**
    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        function_name=function_name_strategy,
    )
    def test_lambda_mapping_sk_starts_with_lambda(
        self,
        layer_name: str,
        function_name: str,
    ):
        """Lambda mapping SK always starts with 'LAMBDA#'."""
        _, sk = generate_lambda_mapping_keys(layer_name, function_name)
        assert sk.startswith("LAMBDA#")


class TestDynamoDBGSIKeyGeneration:
    """Tests for DynamoDB GSI Key Generation."""

    # **DynamoDB GSI Key Generation**
    @settings(max_examples=100)
    @given(
        architecture=architecture_strategy,
        timestamp=timestamp_strategy,
    )
    def test_gsi_key_format(self, architecture: str, timestamp: str):
        """GSI keys follow expected pattern."""
        gsi1pk, gsi1sk = generate_gsi1_keys(architecture, timestamp)
        assert gsi1pk == f"ARCH#{architecture}"
        assert gsi1sk == f"TIMESTAMP#{timestamp}"

    # **DynamoDB GSI Key Generation**
    @settings(max_examples=100)
    @given(
        architecture=architecture_strategy,
        timestamp=timestamp_strategy,
    )
    def test_gsi_pk_starts_with_arch(self, architecture: str, timestamp: str):
        """GSI PK always starts with 'ARCH#'."""
        gsi1pk, _ = generate_gsi1_keys(architecture, timestamp)
        assert gsi1pk.startswith("ARCH#")

    # **DynamoDB GSI Key Generation**
    @settings(max_examples=100)
    @given(
        architecture=architecture_strategy,
        timestamp=timestamp_strategy,
    )
    def test_gsi_sk_starts_with_timestamp(self, architecture: str, timestamp: str):
        """GSI SK always starts with 'TIMESTAMP#'."""
        _, gsi1sk = generate_gsi1_keys(architecture, timestamp)
        assert gsi1sk.startswith("TIMESTAMP#")
