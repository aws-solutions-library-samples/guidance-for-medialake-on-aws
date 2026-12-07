"""Property-based tests for idempotency round-trip.

**Idempotency Round-Trip**

For any mutating request with an idempotency key, executing the request twice
with the same key SHALL return identical responses, and the operation SHALL
only execute once.
"""

from hypothesis import given, settings
from hypothesis import strategies as st
from shared.idempotency import (
    IdempotencyHandler,
    extract_idempotency_key,
    generate_request_hash,
)

# Strategies for generating test data
uuid_strategy = st.uuids().map(str)
request_body_strategy = st.fixed_dictionaries(
    {
        "name": st.text(min_size=1, max_size=50),
        "description": st.text(min_size=0, max_size=100),
    }
)


class MockDynamoDBTable:
    """Mock DynamoDB table for testing."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}

    def get_item(self, Key: dict) -> dict:
        pk = Key["PK"]
        sk = Key["SK"]
        key = f"{pk}#{sk}"
        if key in self.items:
            return {"Item": self.items[key]}
        return {}

    def put_item(self, Item: dict) -> None:
        pk = Item["PK"]
        sk = Item["SK"]
        key = f"{pk}#{sk}"
        self.items[key] = Item

    def delete_item(self, Key: dict) -> None:
        pk = Key["PK"]
        sk = Key["SK"]
        key = f"{pk}#{sk}"
        self.items.pop(key, None)


class MockDynamoDBResource:
    """Mock DynamoDB resource for testing."""

    def __init__(self) -> None:
        self._tables: dict[str, MockDynamoDBTable] = {}

    def Table(self, name: str) -> MockDynamoDBTable:
        if name not in self._tables:
            self._tables[name] = MockDynamoDBTable()
        return self._tables[name]


class TestIdempotencyRoundTrip:
    """Property tests for idempotency round-trip behavior."""

    @settings(max_examples=100)
    @given(
        idempotency_key=uuid_strategy,
        request_body=request_body_strategy,
    )
    def test_same_key_returns_cached_response(
        self, idempotency_key: str, request_body: dict
    ) -> None:
        """Property: Same idempotency key returns cached response without re-execution.

        **Idempotency Round-Trip**
        """
        mock_dynamodb = MockDynamoDBResource()
        handler = IdempotencyHandler("test-table", mock_dynamodb)

        execution_count = 0
        expected_response = {"id": "test-123", "status": "created"}

        def executor():
            nonlocal execution_count
            execution_count += 1
            return expected_response

        # First execution
        response1 = handler.get_or_execute(idempotency_key, request_body, executor)

        # Second execution with same key
        response2 = handler.get_or_execute(idempotency_key, request_body, executor)

        # Should return identical responses
        assert response1 == response2
        assert response1 == expected_response

        # Executor should only be called once
        assert execution_count == 1

    @settings(max_examples=100)
    @given(
        key1=uuid_strategy,
        key2=uuid_strategy,
        request_body=request_body_strategy,
    )
    def test_different_keys_execute_separately(
        self, key1: str, key2: str, request_body: dict
    ) -> None:
        """Property: Different idempotency keys execute separately.

        **Idempotency Round-Trip**
        """
        # Ensure keys are different
        if key1 == key2:
            key2 = key2 + "-different"

        mock_dynamodb = MockDynamoDBResource()
        handler = IdempotencyHandler("test-table", mock_dynamodb)

        execution_count = 0

        def executor():
            nonlocal execution_count
            execution_count += 1
            return {"execution": execution_count}

        # Execute with first key
        response1 = handler.get_or_execute(key1, request_body, executor)

        # Execute with second key
        response2 = handler.get_or_execute(key2, request_body, executor)

        # Both should execute
        assert execution_count == 2
        assert response1 != response2

    @settings(max_examples=100)
    @given(request_body=request_body_strategy)
    def test_generated_key_from_same_body_is_consistent(self, request_body: dict) -> None:
        """Property: Generated key from same request body is always the same.

        **Idempotency Round-Trip**
        """
        mock_dynamodb = MockDynamoDBResource()
        handler = IdempotencyHandler("test-table", mock_dynamodb)

        key1 = handler.generate_key(request_body)
        key2 = handler.generate_key(request_body)

        assert key1 == key2

    @settings(max_examples=100)
    @given(
        body1=request_body_strategy,
        body2=request_body_strategy,
    )
    def test_different_bodies_generate_different_keys(self, body1: dict, body2: dict) -> None:
        """Property: Different request bodies generate different keys."""
        # Ensure bodies are different
        if body1 == body2:
            body2 = {**body2, "extra": "field"}

        mock_dynamodb = MockDynamoDBResource()
        handler = IdempotencyHandler("test-table", mock_dynamodb)

        key1 = handler.generate_key(body1)
        key2 = handler.generate_key(body2)

        assert key1 != key2


class TestIdempotencyKeyExtraction:
    """Property tests for idempotency key extraction from headers."""

    @settings(max_examples=100)
    @given(key=uuid_strategy)
    def test_extracts_key_from_standard_header(self, key: str) -> None:
        """Property: Extracts key from X-Idempotency-Key header."""
        headers = {"X-Idempotency-Key": key}

        extracted = extract_idempotency_key(headers)

        assert extracted == key

    @settings(max_examples=100)
    @given(key=uuid_strategy)
    def test_extracts_key_from_lowercase_header(self, key: str) -> None:
        """Property: Extracts key from lowercase header (case-insensitive)."""
        headers = {"x-idempotency-key": key}

        extracted = extract_idempotency_key(headers)

        assert extracted == key

    def test_returns_none_for_missing_header(self) -> None:
        """Property: Returns None when header is missing."""
        headers = {"Content-Type": "application/json"}

        extracted = extract_idempotency_key(headers)

        assert extracted is None

    def test_returns_none_for_none_headers(self) -> None:
        """Property: Returns None when headers is None."""
        extracted = extract_idempotency_key(None)

        assert extracted is None


class TestRequestHashGeneration:
    """Property tests for request hash generation."""

    @settings(max_examples=100)
    @given(
        method=st.sampled_from(["POST", "PUT", "DELETE"]),
        path=st.text(min_size=1, max_size=100, alphabet="/abcdefghijklmnopqrstuvwxyz-"),
        body=request_body_strategy,
        tenant_id=uuid_strategy,
    )
    def test_same_request_generates_same_hash(
        self, method: str, path: str, body: dict, tenant_id: str
    ) -> None:
        """Property: Same request parameters generate same hash."""
        hash1 = generate_request_hash(method, path, body, tenant_id)
        hash2 = generate_request_hash(method, path, body, tenant_id)

        assert hash1 == hash2

    @settings(max_examples=100)
    @given(
        method=st.sampled_from(["POST", "PUT", "DELETE"]),
        path=st.text(min_size=1, max_size=100, alphabet="/abcdefghijklmnopqrstuvwxyz-"),
        body=request_body_strategy,
        tenant_id=uuid_strategy,
    )
    def test_hash_is_valid_sha256(self, method: str, path: str, body: dict, tenant_id: str) -> None:
        """Property: Generated hash is a valid SHA-256 hex string."""
        hash_value = generate_request_hash(method, path, body, tenant_id)

        # SHA-256 produces 64 hex characters
        assert len(hash_value) == 64
        assert all(c in "0123456789abcdef" for c in hash_value)

    @settings(max_examples=50)
    @given(
        method1=st.sampled_from(["POST", "PUT"]),
        method2=st.sampled_from(["DELETE", "PATCH"]),
        path=st.text(min_size=1, max_size=50, alphabet="/abcdefghijklmnopqrstuvwxyz"),
        body=request_body_strategy,
    )
    def test_different_methods_generate_different_hashes(
        self, method1: str, method2: str, path: str, body: dict
    ) -> None:
        """Property: Different HTTP methods generate different hashes."""
        hash1 = generate_request_hash(method1, path, body)
        hash2 = generate_request_hash(method2, path, body)

        assert hash1 != hash2


class TestIdempotencyInvalidation:
    """Property tests for idempotency cache invalidation."""

    @settings(max_examples=50)
    @given(
        idempotency_key=uuid_strategy,
        request_body=request_body_strategy,
    )
    def test_invalidation_allows_re_execution(
        self, idempotency_key: str, request_body: dict
    ) -> None:
        """Property: After invalidation, same key executes again."""
        mock_dynamodb = MockDynamoDBResource()
        handler = IdempotencyHandler("test-table", mock_dynamodb)

        execution_count = 0

        def executor():
            nonlocal execution_count
            execution_count += 1
            return {"execution": execution_count}

        # First execution
        handler.get_or_execute(idempotency_key, request_body, executor)
        assert execution_count == 1

        # Invalidate
        handler.invalidate(idempotency_key)

        # Second execution should run again
        handler.get_or_execute(idempotency_key, request_body, executor)
        assert execution_count == 2
