"""Test utilities and fixtures for Lambda handler testing.

Provides:
- AWS service mocks using moto
- Lambda context fixtures
- Event generators for different trigger types
- Common assertions
"""

import json
from dataclasses import dataclass
from typing import Any

import pytest


@dataclass
class MockLambdaContext:
    """Mock Lambda context for testing."""

    function_name: str = "test-function"
    function_version: str = "$LATEST"
    invoked_function_arn: str = "arn:aws:lambda:us-east-1:123456789012:function:test-function"
    memory_limit_in_mb: int = 256
    aws_request_id: str = "test-request-id-12345"
    log_group_name: str = "/aws/lambda/test-function"
    log_stream_name: str = "2025/01/01/[$LATEST]abcdef123456"

    def get_remaining_time_in_millis(self) -> int:
        """Return remaining execution time."""
        return 30000  # 30 seconds


@pytest.fixture
def lambda_context() -> MockLambdaContext:
    """Provide a mock Lambda context."""
    return MockLambdaContext()


@pytest.fixture
def set_powertools_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set Powertools environment variables for testing."""
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "test-service")
    monkeypatch.setenv("POWERTOOLS_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "TestNamespace")
    monkeypatch.setenv("POWERTOOLS_TRACE_DISABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "test")


class EventGenerator:
    """Generate test events for different Lambda triggers."""

    @staticmethod
    def api_gateway_rest(
        method: str = "GET",
        path: str = "/items",
        path_parameters: dict[str, str] | None = None,
        query_parameters: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Generate API Gateway REST event."""
        return {
            "resource": path,
            "path": path,
            "httpMethod": method,
            "headers": headers or {"Content-Type": "application/json"},
            "queryStringParameters": query_parameters,
            "pathParameters": path_parameters,
            "body": json.dumps(body) if body else None,
            "isBase64Encoded": False,
            "requestContext": {
                "accountId": "123456789012",
                "apiId": "testapi",
                "httpMethod": method,
                "identity": {
                    "sourceIp": "127.0.0.1",
                    "userAgent": "test-agent",
                },
                "path": path,
                "protocol": "HTTP/1.1",
                "requestId": "test-request-id",
                "requestTime": "01/Jan/2025:00:00:00 +0000",
                "resourcePath": path,
                "stage": "test",
            },
        }

    @staticmethod
    def api_gateway_http(
        method: str = "GET",
        path: str = "/items",
        path_parameters: dict[str, str] | None = None,
        query_parameters: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate API Gateway HTTP (v2) event."""
        return {
            "version": "2.0",
            "routeKey": f"{method} {path}",
            "rawPath": path,
            "rawQueryString": "",
            "headers": {"content-type": "application/json"},
            "queryStringParameters": query_parameters,
            "pathParameters": path_parameters,
            "body": json.dumps(body) if body else None,
            "isBase64Encoded": False,
            "requestContext": {
                "accountId": "123456789012",
                "apiId": "testapi",
                "http": {
                    "method": method,
                    "path": path,
                    "protocol": "HTTP/1.1",
                    "sourceIp": "127.0.0.1",
                    "userAgent": "test-agent",
                },
                "requestId": "test-request-id",
                "time": "01/Jan/2025:00:00:00 +0000",
            },
        }

    @staticmethod
    def sqs_batch(
        messages: list[dict[str, Any]],
        queue_name: str = "test-queue",
    ) -> dict[str, Any]:
        """Generate SQS batch event."""
        records = []
        for i, msg in enumerate(messages):
            records.append(
                {
                    "messageId": f"msg-{i}",
                    "receiptHandle": f"handle-{i}",
                    "body": json.dumps(msg),
                    "attributes": {
                        "ApproximateReceiveCount": "1",
                        "SentTimestamp": "1704067200000",
                        "SenderId": "SENDER123",
                        "ApproximateFirstReceiveTimestamp": "1704067200000",
                    },
                    "messageAttributes": {},
                    "md5OfBody": "abc123",
                    "eventSource": "aws:sqs",
                    "eventSourceARN": f"arn:aws:sqs:us-east-1:123456789012:{queue_name}",
                    "awsRegion": "us-east-1",
                }
            )
        return {"Records": records}

    @staticmethod
    def s3_event(
        bucket: str,
        key: str,
        event_name: str = "ObjectCreated:Put",
        size: int = 1024,
    ) -> dict[str, Any]:
        """Generate S3 event."""
        return {
            "Records": [
                {
                    "eventVersion": "2.1",
                    "eventSource": "aws:s3",
                    "awsRegion": "us-east-1",
                    "eventTime": "2025-01-01T00:00:00.000Z",
                    "eventName": event_name,
                    "userIdentity": {"principalId": "EXAMPLE"},
                    "requestParameters": {"sourceIPAddress": "127.0.0.1"},
                    "responseElements": {},
                    "s3": {
                        "s3SchemaVersion": "1.0",
                        "configurationId": "test-config",
                        "bucket": {
                            "name": bucket,
                            "ownerIdentity": {"principalId": "EXAMPLE"},
                            "arn": f"arn:aws:s3:::{bucket}",
                        },
                        "object": {
                            "key": key,
                            "size": size,
                            "eTag": "abc123",
                            "sequencer": "123456",
                        },
                    },
                }
            ]
        }

    @staticmethod
    def eventbridge_event(
        source: str,
        detail_type: str,
        detail: dict[str, Any],
    ) -> dict[str, Any]:
        """Generate EventBridge event."""
        return {
            "version": "0",
            "id": "test-event-id",
            "detail-type": detail_type,
            "source": source,
            "account": "123456789012",
            "time": "2025-01-01T00:00:00Z",
            "region": "us-east-1",
            "resources": [],
            "detail": detail,
        }

    @staticmethod
    def dynamodb_stream(
        records: list[dict[str, Any]],
        event_name: str = "INSERT",
    ) -> dict[str, Any]:
        """Generate DynamoDB Streams event."""
        stream_records = []
        for i, record in enumerate(records):
            stream_records.append(
                {
                    "eventID": f"event-{i}",
                    "eventVersion": "1.1",
                    "dynamodb": {
                        "Keys": record.get("Keys", {"pk": {"S": f"pk-{i}"}}),
                        "NewImage": record.get("NewImage"),
                        "OldImage": record.get("OldImage"),
                        "SequenceNumber": f"1000000000{i}",
                        "SizeBytes": 100,
                        "StreamViewType": "NEW_AND_OLD_IMAGES",
                    },
                    "awsRegion": "us-east-1",
                    "eventName": event_name,
                    "eventSourceARN": "arn:aws:dynamodb:us-east-1:123456789012:table/test-table/stream/2025-01-01T00:00:00.000",
                    "eventSource": "aws:dynamodb",
                }
            )
        return {"Records": stream_records}

    @staticmethod
    def scheduled_event(
        rule_name: str = "test-rule",
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate CloudWatch Scheduled Event."""
        return {
            "version": "0",
            "id": "test-event-id",
            "detail-type": "Scheduled Event",
            "source": "aws.events",
            "account": "123456789012",
            "time": "2025-01-01T00:00:00Z",
            "region": "us-east-1",
            "resources": [f"arn:aws:events:us-east-1:123456789012:rule/{rule_name}"],
            "detail": detail or {},
        }

    @staticmethod
    def sns_event(
        message: dict[str, Any] | str,
        topic_arn: str = "arn:aws:sns:us-east-1:123456789012:test-topic",
        subject: str | None = None,
    ) -> dict[str, Any]:
        """Generate SNS event."""
        return {
            "Records": [
                {
                    "EventVersion": "1.0",
                    "EventSubscriptionArn": f"{topic_arn}:subscription-id",
                    "EventSource": "aws:sns",
                    "Sns": {
                        "Type": "Notification",
                        "MessageId": "test-message-id",
                        "TopicArn": topic_arn,
                        "Subject": subject,
                        "Message": json.dumps(message) if isinstance(message, dict) else message,
                        "Timestamp": "2025-01-01T00:00:00.000Z",
                        "SignatureVersion": "1",
                        "Signature": "test-signature",
                        "SigningCertUrl": "https://sns.us-east-1.amazonaws.com/cert.pem",
                        "UnsubscribeUrl": "https://sns.us-east-1.amazonaws.com/unsubscribe",
                        "MessageAttributes": {},
                    },
                }
            ]
        }


class Assertions:
    """Common test assertions for Lambda responses."""

    @staticmethod
    def api_response_ok(response: dict[str, Any]) -> None:
        """Assert API Gateway response is 200 OK."""
        assert response["statusCode"] == 200
        assert "body" in response

    @staticmethod
    def api_response_created(response: dict[str, Any]) -> None:
        """Assert API Gateway response is 201 Created."""
        assert response["statusCode"] == 201
        assert "body" in response

    @staticmethod
    def api_response_bad_request(response: dict[str, Any]) -> None:
        """Assert API Gateway response is 400 Bad Request."""
        assert response["statusCode"] == 400

    @staticmethod
    def api_response_not_found(response: dict[str, Any]) -> None:
        """Assert API Gateway response is 404 Not Found."""
        assert response["statusCode"] == 404

    @staticmethod
    def api_response_error(response: dict[str, Any]) -> None:
        """Assert API Gateway response is 500 Internal Server Error."""
        assert response["statusCode"] == 500

    @staticmethod
    def sqs_batch_success(response: dict[str, Any]) -> None:
        """Assert SQS batch processing succeeded with no failures."""
        assert "batchItemFailures" in response
        assert len(response["batchItemFailures"]) == 0

    @staticmethod
    def sqs_batch_partial_failure(response: dict[str, Any], expected_failures: int) -> None:
        """Assert SQS batch has expected number of failures."""
        assert "batchItemFailures" in response
        assert len(response["batchItemFailures"]) == expected_failures
