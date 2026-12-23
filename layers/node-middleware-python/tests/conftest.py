"""Shared pytest fixtures for the ``node_middleware`` layer tests.

Wires the layer source onto ``sys.path`` so tests can ``import
node_middleware`` without installing the layer, and provides a handful
of helper fixtures (moto-backed S3 / Secrets Manager clients, a canonical
event, and stub ``boto3`` Lambda context) that most tests need.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

# Ensure the layer source is importable BEFORE any node_middleware import.
_LAYER_PYTHON_DIR = Path(__file__).resolve().parent.parent / "python"
if str(_LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(_LAYER_PYTHON_DIR))

#: Region every moto-backed fixture and every client in these tests must agree on.
_TEST_REGION = "us-east-1"


def pytest_configure(config):
    """Pin the AWS environment so these tests do not depend on the caller's.

    moto keeps a SEPARATE backend per region. The fixtures below create their
    clients with an explicit ``region_name``, but the code under test builds its
    own clients with no region — correct in production, where the Lambda runtime
    always sets ``AWS_REGION`` — so those clients inherit whatever region the
    developer or CI happens to export. When that differs from the fixtures',
    a secret is written to one backend and read from another, and the read fails
    with ``ResourceNotFoundException`` even though the fixture just created it.
    ``test_resolved_config_never_persists_secret_plaintext`` failed exactly this
    way under ``AWS_REGION=us-west-2`` while passing under ``us-east-1``.

    The region is FORCED rather than defaulted: an ambient region is usually a
    real one, so ``setdefault`` would leave the mismatch in place, which is the
    bug this exists to prevent. Credentials are stubbed for the same reason moto
    suites normally stub them — so a gap in the mock surfaces as an auth failure
    instead of reaching real AWS.
    """
    os.environ["AWS_DEFAULT_REGION"] = _TEST_REGION
    os.environ["AWS_REGION"] = _TEST_REGION
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
    os.environ.setdefault("AWS_SECURITY_TOKEN", "testing")
    os.environ.setdefault("AWS_SESSION_TOKEN", "testing")


# Defer the ``moto`` import — some test files may not need it and we
# want ``pytest --collect-only`` to work even if moto is missing.
def _import_moto() -> Any:
    import moto

    return moto


DATA_BUCKET = "pipeline-data-test"
DERIVED_BUCKET = "derived-media-test"
CONTENT_BUCKET = "pipeline-content-test"
TENANT_ID = "tenant-abc"
PIPELINE_ID = "pipe-001"
PIPELINE_NAME = "Send a welcome email"
TRIGGERED_BY = "user-001"
EXECUTION_ID = "exec-001"
INSTANCE_ID = "inst-001"
#: The SFN state name the node compiled to — deliberately DIFFERENT from
#: INSTANCE_ID, because the state name is the node's alias while the instance
#: id is its graph identity. Conflating the two is what silently broke
#: per-step log resolution.
STEP_NAME = "send_email"


@pytest.fixture()
def moto_aws():
    """Provide a combined moto mock for S3 / Secrets Manager / EventBridge."""
    moto = _import_moto()
    with moto.mock_aws():
        yield


@pytest.fixture()
def s3_client(moto_aws):
    import boto3

    client = boto3.client("s3", region_name=_TEST_REGION)
    client.create_bucket(Bucket=DATA_BUCKET)
    client.create_bucket(Bucket=CONTENT_BUCKET)
    return client


@pytest.fixture()
def secrets_client(moto_aws):
    import boto3

    return boto3.client("secretsmanager", region_name=_TEST_REGION)


@pytest.fixture()
def events_client(moto_aws):
    import boto3

    client = boto3.client("events", region_name=_TEST_REGION)
    return client


@pytest.fixture()
def execution_prefix() -> str:
    return f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"


@pytest.fixture()
def base_context(execution_prefix: str) -> dict[str, Any]:
    """Return the ``context`` block that SFN would pass to a node Lambda."""
    return {
        "pipeline_id": PIPELINE_ID,
        "execution_id": EXECUTION_ID,
        "tenant_id": TENANT_ID,
        "node_id": "send-email",
        "instance_id": INSTANCE_ID,
        "version": "1.0.0",
        # From the start input: the pipeline's name and the user who started the run.
        "pipeline_name": PIPELINE_NAME,
        "triggered_by": TRIGGERED_BY,
        # SFN state name + redrive epoch, baked into the ASL context block by
        # SfnDefinitionGenerator._build_node_context ($$.State.Name /
        # $$.Execution.RedriveCount). step_name is the step-row key; the
        # redrive epoch is its ATTEMPT# discriminator.
        "step_name": STEP_NAME,
        "redrive_epoch": 0,
        "retry_attempt": 0,
        "data_bucket": DATA_BUCKET,
        "derived_bucket": DERIVED_BUCKET,
        "execution_prefix": execution_prefix,
        "config": {"recipients": ["user@example.com"]},
    }


@pytest.fixture()
def base_event(base_context: dict[str, Any], execution_prefix: str) -> dict[str, Any]:
    """Return the Lambda event in the new ``{payload_uri, context}`` shape."""
    payload_uri = f"s3://{DATA_BUCKET}/{execution_prefix}nodes/{INSTANCE_ID}/input.json"
    return {"payload_uri": payload_uri, "context": base_context}


class _FakeLambdaContext:
    """Minimal stand-in for ``LambdaContext`` with a configurable deadline."""

    #: Mirrors the real ``LambdaContext`` observability attributes the
    #: middleware reports on its NodeRun events.
    log_group_name = "/aws/lambda/ml2-dev-pipe-test-send_email"
    log_stream_name = "2026/07/28/[$LATEST]0123456789abcdef0123456789abcdef"
    aws_request_id = "11111111-2222-3333-4444-555555555555"

    def __init__(self, remaining_ms: int = 600_000) -> None:
        self._remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self) -> int:
        return self._remaining_ms


@pytest.fixture()
def lambda_context():
    return _FakeLambdaContext()


def seed_input(
    s3_client: Any,
    *,
    bucket: str = DATA_BUCKET,
    prefix: str | None = None,
    instance_id: str = INSTANCE_ID,
    data: dict[str, Any] | None = None,
    source_instance_id: str = "trigger",
) -> str:
    """Write a canonical ``input.json`` to S3 and return its URI."""
    import json as _json

    if prefix is None:
        prefix = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"
    key = f"{prefix}nodes/{instance_id}/input.json"
    payload = {
        "data": data or {"body": "hello"},
        "source_instance_id": source_instance_id,
        "source_handle": "",
        "artifacts": {},
    }
    s3_client.put_object(Bucket=bucket, Key=key, Body=_json.dumps(payload))
    return f"s3://{bucket}/{key}"


@pytest.fixture(autouse=True)
def _isolate_secret_cache():
    """Clear the module-level secret cache around every test.

    ``resolve_secrets`` caches resolved values for 15 minutes at module level so a
    warm Lambda container does not re-fetch on each invocation. That cache is
    process-global, so without this fixture one test's fetch satisfies the next
    test's lookup and any assertion counting ``GetSecretValue`` calls silently
    measures nothing.
    """
    from medialake_node_core.secrets import clear_secret_cache

    clear_secret_cache()
    yield
    clear_secret_cache()


@pytest.fixture(autouse=True)
def _isolate_credentials():
    """Clear the warm-container credential cache and any leftover redactor.

    Both are process-global by design (see ``credentials`` / ``redaction``), so a
    test that fails mid-invocation must not leave its secrets scrubbing the next.
    """
    from medialake_node_core import redaction
    from medialake_node_core.credentials import clear_credential_cache

    clear_credential_cache()
    redaction.deactivate()
    yield
    clear_credential_cache()
    redaction.deactivate()
