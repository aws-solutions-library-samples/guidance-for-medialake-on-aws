"""The per-pipeline role's S3 statements stay inside the pipeline permissions boundary.

The provisioner (``backend/src/pipelines/infra/provisioner.py``) builds the role's inline
policy at run time; the boundary (``PipelineRuntimePermsBoundary``) is synthesized here. The
boundary is a ceiling, so an inline grant it does not cover is silently capped away, and a
boundary wider than the generator's grants is a ceiling that does nothing.

The backend suite checks the generated S3 statements into
``backend/tests/pipelines/fixtures/pipeline_role_s3_statements.json`` (and fails when they
drift from the generator). This test evaluates that fixture against the synthesized boundary:

* every action the inline policy grants on every resource it names is allowed by the
  boundary (nothing is capped away), and
* the boundary allows nothing on a platform bucket other than ``runtime-data``, ``derived``
  and ``uploads``, and nothing on the CDK bootstrap bucket.

The fixture and the stack use the same deployment: prefix ``mlake``, environment ``dev``,
account ``123456789012``.
"""

from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from constants import PlatformBuckets
from tests.stacks.test_pipelines_service_stack import _create_stack

_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "backend/tests/pipelines/fixtures/pipeline_role_s3_statements.json"
)
_ACCOUNT7 = "1234567"
_REGION = "us-east-1"


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


@pytest.fixture(scope="module")
def boundary() -> list[dict]:
    template = _create_stack()
    for res in template.find_resources("AWS::IAM::ManagedPolicy").values():
        props = res["Properties"]
        if props.get("ManagedPolicyName") == "mlake-dev-pipeline-perms-boundary":
            return [s for s in props["PolicyDocument"]["Statement"] if s["Effect"] == "Allow"]
    raise AssertionError("pipeline permissions boundary not found")


def _boundary_allows(boundary: list[dict], action: str, arn: str) -> bool:
    for statement in boundary:
        if not any(fnmatchcase(action, a) for a in _as_list(statement["Action"])):
            continue
        if "NotResource" in statement:
            if not any(fnmatchcase(arn, r) for r in _as_list(statement["NotResource"])):
                return True
            continue
        for resource in _as_list(statement.get("Resource")):
            if isinstance(resource, str) and fnmatchcase(arn, resource):
                return True
    return False


def _sample(pattern: str) -> str:
    """A concrete ARN the pattern matches: each ``*`` becomes a plausible segment."""
    return re.sub(r"\*", "x", pattern.replace(f"{_ACCOUNT7}-*", f"{_ACCOUNT7}-{_REGION}"))


def _fixture_statements() -> list[dict]:
    statements = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    assert statements, "the fixture holds no S3 statement"
    return statements


def test_the_fixture_is_the_shape_this_test_expects():
    sids = {s["Sid"] for s in _fixture_statements()}
    assert "S3DataAccessGeneral" in sids
    assert "PlatformTenantObjects" in sids


@pytest.mark.parametrize("statement", _fixture_statements(), ids=lambda s: s["Sid"])
def test_every_inline_grant_is_inside_the_boundary(boundary, statement):
    actions = _as_list(statement["Action"])
    if "NotResource" in statement:
        # The general grant: any bucket that is not the platform's own.
        targets = ["arn:aws:s3:::customer-live-channel", "arn:aws:s3:::customer-live-channel/a/b"]
    else:
        targets = [_sample(r) for r in _as_list(statement["Resource"])]
    capped = [
        (action, arn)
        for action in actions
        for arn in targets
        if not _boundary_allows(boundary, action, arn)
    ]
    assert not capped, f"{statement['Sid']}: the boundary caps away {capped}"


@pytest.mark.parametrize(
    "name", [n for n in PlatformBuckets.NAMES if n not in ("runtime-data", "derived", "uploads")]
)
@pytest.mark.parametrize("action", ["s3:GetObject", "s3:PutObject", "s3:ListBucket"])
def test_the_boundary_reaches_no_other_platform_bucket(boundary, name, action):
    bucket = f"arn:aws:s3:::mlake-dev-{name}-{_ACCOUNT7}-{_REGION}"
    for arn in (bucket, f"{bucket}/tenant/t-1/x"):
        assert not _boundary_allows(boundary, action, arn), (name, action)


def test_the_boundary_reaches_no_bootstrap_bucket(boundary):
    for action in ("s3:GetObject", "s3:PutObject"):
        assert not _boundary_allows(
            boundary, action, "arn:aws:s3:::cdk-hnb659fds-assets-123456789012-us-east-1/a.zip"
        )


def test_the_boundary_lets_deletes_only_under_the_state_and_buffer_prefixes(boundary):
    bucket = f"arn:aws:s3:::mlake-dev-runtime-data-{_ACCOUNT7}-{_REGION}"
    assert _boundary_allows(boundary, "s3:DeleteObject", f"{bucket}/pipeline-state/t/p/x")
    assert _boundary_allows(boundary, "s3:DeleteObject", f"{bucket}/completion-buffer/t/j")
    assert not _boundary_allows(boundary, "s3:DeleteObject", f"{bucket}/executions/t/x")
    assert not _boundary_allows(boundary, "s3:DeleteObject", "arn:aws:s3:::customer/x")
