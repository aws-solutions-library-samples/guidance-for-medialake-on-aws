"""Test doubles for the OpenSearch provisioner tests."""


class FakeLambdaContext:
    """Minimal Lambda context for the provisioner handler.

    ``handler._compute_deadline`` derives its retry budget from
    ``get_remaining_time_in_millis()``. These tests predate that function and
    passed ``None``, so every call raised AttributeError once the modules became
    importable. Five minutes matches the provisioner's deployed timeout.
    """

    function_name: str = "test-opensearch-provisioner"
    memory_limit_in_mb: int = 512
    aws_request_id: str = "test-request-id"

    def get_remaining_time_in_millis(self) -> int:
        return 300_000
