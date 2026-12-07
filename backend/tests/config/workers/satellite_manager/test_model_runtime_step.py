"""The satellite manager's ``MODEL_RUNTIME`` step.

A fake CloudFormation client: the step's logic is when to create, update, wait or stop, and that
it always runs the stack as the foundation deployer role. A real deployment is exercised outside this suite.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

_config_src = str(Path(__file__).resolve().parents[4] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

from workers.satellite_manager import model_runtime as mr  # noqa: E402

LOC = "210987654321"
DEPLOYER = f"arn:aws:iam::{LOC}:role/ml-dev-modelctl-foundation-deployer"


class FakeCfn:
    def __init__(self) -> None:
        self.stack: dict[str, Any] | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def describe_stacks(self, StackName: str) -> dict[str, Any]:
        if self.stack is None:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": f"Stack with id {StackName} does not exist",
                    }
                },
                "DescribeStacks",
            )
        return {"Stacks": [self.stack]}

    def create_stack(self, **kw: Any) -> None:
        self.calls.append(("create", kw))
        self.stack = {"StackStatus": "CREATE_IN_PROGRESS", "Tags": kw["Tags"]}
        self.body = kw["TemplateBody"]

    def update_stack(self, **kw: Any) -> None:
        self.calls.append(("update", kw))
        assert self.stack is not None
        self.stack = {**self.stack, "StackStatus": "UPDATE_IN_PROGRESS", "Tags": kw["Tags"]}
        self.body = kw["TemplateBody"]

    def get_template(self, StackName: str, TemplateStage: str) -> dict[str, Any]:  # noqa: N803
        # CloudFormation returns a JSON template as a parsed value.
        return {"TemplateBody": json.loads(self.body)}

    def finish(self, status: str = "CREATE_COMPLETE", **extra: Any) -> None:
        assert self.stack is not None
        self.stack = {
            **self.stack,
            "StackStatus": status,
            "Outputs": [{"OutputKey": "FoundationVersion", "OutputValue": "1.0.0"}],
            **extra,
        }


@pytest.fixture(autouse=True)
def primary(monkeypatch) -> None:
    monkeypatch.setattr(mr, "PRIMARY_ACCOUNT_ID", "555566667777")
    monkeypatch.setattr(mr, "PRIMARY_REGION", "eu-west-1")


def _event(**over: Any) -> dict[str, Any]:
    event = {
        "action": "MODEL_RUNTIME",
        "satellite_id": "sat-1",
        "tenant_id": "PLATFORM",
        "account_id": LOC,
        "region": "eu-central-1",
        "stack_name": "ml-dev-modelctl-foundation",
        "template_body": '{"Resources":{}}',
        "deployer_role_arn": DEPLOYER,
        "tags": {"medialake:location": "loc-eu-central-1-a"},
    }
    event.update(over)
    return event


def test_create_then_wait_then_complete_with_outputs() -> None:
    cfn = FakeCfn()
    assert mr.advance(_event(), cfn)["status"] == "in_progress"
    (call,) = cfn.calls
    kind, kw = call
    assert (
        kind == "create"
        and kw["RoleARN"] == DEPLOYER
        and kw["Capabilities"] == ["CAPABILITY_NAMED_IAM"]
    )
    assert kw["Tags"] == [{"Key": "medialake:location", "Value": "loc-eu-central-1-a"}]
    assert mr.advance(_event(), cfn) == {
        "status": "in_progress",
        "stack_status": "CREATE_IN_PROGRESS",
    }
    cfn.finish()
    done = mr.advance(_event(), cfn)
    assert done["status"] == "complete" and done["outputs"] == {"FoundationVersion": "1.0.0"}
    assert len(cfn.calls) == 1  # replaying an applied template changes nothing


def test_a_new_template_updates_the_stack() -> None:
    cfn = FakeCfn()
    mr.advance(_event(), cfn)
    cfn.finish()
    assert (
        mr.advance(_event(template_body='{"Resources":{"X":{}}}'), cfn)["status"] == "in_progress"
    )
    assert [k for k, _ in cfn.calls] == ["create", "update"]
    assert cfn.calls[1][1]["RoleARN"] == DEPLOYER


def test_a_rolled_back_update_is_retried_with_the_template() -> None:
    cfn = FakeCfn()
    mr.advance(_event(), cfn)
    cfn.finish(status="UPDATE_ROLLBACK_COMPLETE")
    assert mr.advance(_event(), cfn)["status"] == "in_progress"
    assert cfn.calls[-1][0] == "update"


def test_a_failed_create_reports_the_reason() -> None:
    cfn = FakeCfn()
    mr.advance(_event(), cfn)
    cfn.finish(status="ROLLBACK_COMPLETE", StackStatusReason="KMS key policy invalid")
    out = mr.advance(_event(), cfn)
    assert out == {
        "status": "failed",
        "stack_status": "ROLLBACK_COMPLETE",
        "reason": "KMS key policy invalid",
    }


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"tenant_id": "tenant-a"}, "PLATFORM"),
        ({"account_id": "555566667777", "region": "eu-west-1"}, "primary"),
        ({"deployer_role_arn": "arn:aws:iam::555566667777:role/x"}, "location account"),
        ({"template_body": ""}, "template_body"),
    ],
)
def test_refusals_touch_nothing(over, message) -> None:
    cfn = FakeCfn()
    with pytest.raises(mr.FoundationRefused, match=message):
        mr.advance(_event(**over), cfn)
    assert cfn.calls == []
    assert mr.handler(_event(**over), None)["status"] == "refused"


def test_the_satellite_manager_routes_the_action(monkeypatch) -> None:
    from workers.satellite_manager import handler as h

    seen = {}

    def fake(event, context):  # noqa: ANN001, ANN202
        seen.update(event)
        return {"status": "complete"}

    monkeypatch.setitem(sys.modules, "model_runtime", type(sys)("model_runtime"))
    sys.modules["model_runtime"].handler = fake
    assert h.handler(_event(), None) == {"status": "complete"}
    assert seen["stack_name"] == "ml-dev-modelctl-foundation"


# ── lookup, stage_code, delete ───────────────────────────────────────────────

import hashlib  # noqa: E402

CODE_BUCKET = f"ml-dev-connector-artifacts-{LOC}-eu-central-1"
PRIMARY_BUCKET = "ml-dev-layer-artifacts-1234567-eu-west-1"


class FakeS3:
    def __init__(self, bucket: str = CODE_BUCKET) -> None:
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}

    def head_object(self, Bucket: str, Key: str) -> None:
        from botocore.exceptions import ClientError

        assert Bucket == self.bucket
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        import io

        assert Bucket == self.bucket
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> None:
        assert Bucket == self.bucket
        self.objects[Key] = Body

    def list_objects_v2(self, Bucket: str, Prefix: str = "") -> dict[str, Any]:
        return {"Contents": [{"Key": k} for k in self.objects if k.startswith(Prefix)]}

    def delete_objects(self, Bucket: str, Delete: dict[str, Any]) -> None:
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"])


class FakeEc2:
    def describe_managed_prefix_lists(self, Filters):  # noqa: ANN001, ANN201, N803
        assert Filters[0]["Values"] == ["com.amazonaws.eu-central-1.s3"]
        return {"PrefixLists": [{"PrefixListId": "pl-6ea54007"}]}


def _key(body: bytes, kind: str = "agent") -> str:
    return f"modelctl/location-code/{kind}/{hashlib.sha256(body).hexdigest()}.zip"


@pytest.fixture
def home_bucket(monkeypatch) -> FakeS3:
    monkeypatch.setattr(mr, "PRIMARY_ARTIFACT_BUCKET", PRIMARY_BUCKET)
    return FakeS3(PRIMARY_BUCKET)


def test_lookup_finds_the_regions_s3_prefix_list() -> None:
    event = _event(step="lookup")
    mr._check(event)
    assert mr.lookup(event, FakeEc2()) == {"status": "complete", "s3_prefix_list_id": "pl-6ea54007"}


def test_stage_code_copies_from_home_into_the_satellite_artifact_bucket(home_bucket) -> None:
    key = _key(b"zip-bytes")
    home_bucket.objects[key] = b"zip-bytes"
    event = _event(step="stage_code", code_bucket=CODE_BUCKET, keys=[key])
    mr._check(event)
    s3 = FakeS3()
    assert mr.stage_code(event, home_bucket, s3) == {
        "status": "complete",
        "staged": [key],
        "present": [],
    }
    assert s3.objects == {key: b"zip-bytes"}
    # A replay finds it and copies nothing.
    assert mr.stage_code(event, home_bucket, s3)["present"] == [key]


def test_stage_code_refuses_a_hash_mismatch_a_foreign_bucket_and_bad_keys(home_bucket) -> None:
    key = _key(b"zip-bytes")
    home_bucket.objects[key] = b"other"
    event = _event(step="stage_code", code_bucket=CODE_BUCKET, keys=[key])
    with pytest.raises(mr.FoundationRefused, match="does not match"):
        mr.stage_code(event, home_bucket, FakeS3())
    with pytest.raises(mr.FoundationRefused, match="artifact bucket"):
        mr._check(_event(step="stage_code", code_bucket="ml-dev-pipeline-io", keys=[key]))
    with pytest.raises(mr.FoundationRefused, match="keys"):
        mr._check(_event(step="stage_code", code_bucket=CODE_BUCKET, keys=["agent/x.zip"]))


def test_delete_removes_the_stack_then_only_the_location_code() -> None:
    cfn, s3 = FakeCfn(), FakeS3()
    mr.advance(_event(), cfn)
    cfn.finish()
    s3.objects = {_key(b"a"): b"a", "layers/shared-utilities/latest.zip": b"l"}
    deleted: list[str] = []
    cfn.delete_stack = lambda StackName: deleted.append(StackName)  # type: ignore[attr-defined]
    event = _event(step="delete", code_bucket=CODE_BUCKET)
    assert mr.delete(event, cfn, s3)["status"] == "in_progress"
    assert deleted == ["ml-dev-modelctl-foundation"] and len(s3.objects) == 2
    cfn.stack = None
    assert mr.delete(event, cfn, s3) == {"status": "complete", "stack_status": "DELETE_COMPLETE"}
    assert s3.objects == {"layers/shared-utilities/latest.zip": b"l"}


def test_an_unknown_step_is_refused() -> None:
    assert mr.handler(_event(step="drop"), None)["status"] == "refused"


def test_a_failed_rollback_is_continued_as_the_deployer() -> None:
    cfn = FakeCfn()
    mr.advance(_event(), cfn)
    cfn.finish(status="UPDATE_ROLLBACK_FAILED")
    continued: list[dict[str, Any]] = []
    cfn.continue_update_rollback = lambda **kw: continued.append(kw)  # type: ignore[attr-defined]
    assert mr.advance(_event(), cfn)["status"] == "in_progress"
    assert continued == [{"StackName": "ml-dev-modelctl-foundation", "RoleARN": DEPLOYER}]
