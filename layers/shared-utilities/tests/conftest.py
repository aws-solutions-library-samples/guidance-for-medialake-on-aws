"""Test harness for the shared-utilities layer.

Pins the AWS region and dummy credentials.

WHY THIS IS NEEDED
------------------
Several tests create fixtures in an explicit region — ``boto3.client("secretsmanager",
region_name="us-east-1")`` — and then exercise code that builds its own client from the
AMBIENT default. When the two disagree, moto serves the fixture from one region and the
code looks in another, and the failure is

    ResourceNotFoundException: Secrets Manager can't find the specified secret

which reads as a missing fixture rather than a region mismatch. Ten tests failed this way
on a machine whose ``AWS_DEFAULT_REGION`` was ``us-west-2``, and passed on any machine
where it happened to be ``us-east-1`` — so the suite's result depended on the developer's
shell.

Credentials are pinned too, so a machine with real ambient credentials cannot have a moto
test reach a live account.
"""

from __future__ import annotations

import os

import pytest

_REGION = "us-east-1"


@pytest.fixture(autouse=True, scope="session")
def _pin_aws_environment() -> None:
    # Set rather than monkeypatched: boto3 reads these when a client is constructed, and
    # some modules build a cached client at import time — before any function-scoped
    # fixture would run.
    os.environ["AWS_DEFAULT_REGION"] = _REGION
    os.environ["AWS_REGION"] = _REGION
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
    os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
