"""What each phase may touch, and when it raises or blocks."""

import pytest
from deployment_residue.scope import Scope

from deployment_residue import format_blocked, sweep

from .fakes import ACCOUNT, client_error

HOME = "eu-west-1"


def scope(**kw):
    return Scope("m2", "dev", home_region=HOME, account=ACCOUNT, **kw)


def live_world(world, template=None):
    """A live deployment (one stack owning a bucket) plus data stores and dead debris."""
    bucket = f"m2-dev-media-{ACCOUNT[:7]}-{HOME}"
    world.add_stack(
        HOME,
        "m2-dev-CoreStack",
        resources={bucket: ("MediaBucket", "AWS::S3::Bucket")},
        template=template
        or {"Resources": {"MediaBucket": {"Type": "AWS::S3::Bucket", "DeletionPolicy": "Delete"}}},
    )
    world.add_stack(HOME, "m2-dev-Dead", status="ROLLBACK_COMPLETE")
    world.add_stack(HOME, "m2-dev-Stuck", status="DELETE_FAILED")
    world.add_bucket(bucket, keys=30)
    world.table_buckets["m2-dev-cold"] = {"ns": ["t1"]}
    world.vector_buckets["m2-dev-vec"] = ["i1"]
    world.add_acl(HOME, "REGIONAL", "m2-dev-acl")
    world.add_alias("alias/m2-dev-key", "k1")
    world.buses[HOME] = {"m2-dev-events": {}}
    world.ddb.append("m2-dev-table")
    return bucket


def test_teardown_start_touches_only_classes_1_10_11_13(world):
    bucket = live_world(world)
    # the bucket and stores are owned by the live stack: owned_by_live_stack must be bypassed here
    world.stacks[HOME]["m2-dev-CoreStack"]["resources"].update(
        {"m2-dev-cold": ("Cold", "x"), "m2-dev-vec": ("Vec", "x")}
    )
    result = sweep(scope(), world.client, "teardown_start")
    assert world.buckets[bucket] == []  # emptied, not deleted
    assert world.table_buckets == {
        "m2-dev-cold": {}
    }  # tables and namespaces gone, bucket left to CloudFormation
    assert world.vector_buckets == {"m2-dev-vec": []}
    assert "m2-dev-Dead" not in world.stacks[HOME]
    assert "m2-dev-Stuck" in world.stacks[HOME]  # DELETE_FAILED is not retried this early
    assert world.waf_acls[(HOME, "REGIONAL")] and world.aliases and world.buses[HOME] and world.ddb
    deleted = {c[2] for c in world.mutations}
    assert deleted <= {
        "delete_stack",
        "delete_objects",
        "delete_table",
        "delete_namespace",
        "delete_index",
    }
    assert result["blocked"] == [] and result["pending"] == []


def test_teardown_start_never_empties_retain_buckets_or_unowned_buckets(world):
    bucket = live_world(
        world,
        {"Resources": {"MediaBucket": {"Type": "AWS::S3::Bucket", "DeletionPolicy": "Retain"}}},
    )
    other = f"m2-dev-other-{ACCOUNT[:7]}-{HOME}"
    world.add_bucket(other, keys=3)  # no stack owns it: CloudFormation will not delete it
    result = sweep(scope(), world.client, "teardown_start")
    assert len(world.buckets[bucket]) == 30 and len(world.buckets[other]) == 3
    assert "delete_objects" not in world.names()
    assert any("DeletionPolicy Retain" in i for i in result["info"])


def test_teardown_start_absent_policy_is_cloudformation_default_delete(world):
    bucket = live_world(world, {"Resources": {"MediaBucket": {"Type": "AWS::S3::Bucket"}}})
    sweep(scope(), world.client, "teardown_start")
    assert world.buckets[bucket] == []


def test_teardown_start_unreadable_template_keeps_bucket(world):
    bucket = live_world(world)
    world.failures[("cloudformation", "get_template")] = client_error("ValidationError")
    sweep(scope(), world.client, "teardown_start")
    assert len(world.buckets[bucket]) == 30


def test_teardown_end_retries_delete_failed_with_retain_resources(world):
    world.add_stack(HOME, "m2-dev-Stuck", status="DELETE_FAILED", resources={"p": ("Res", "x")})
    sweep(scope(), world.client, "teardown_end")
    call = [c for c in world.calls if c[2] == "delete_stack"][0]
    assert call[3]["StackName"] == "m2-dev-Stuck" and call[3]["RetainResources"] == ["Res"]


def test_teardown_end_never_raises_and_reports(world):
    world.add_acl(HOME, "REGIONAL", "m2-dev-acl")
    world.failures[("wafv2", "list_web_acls")] = RuntimeError("boom")
    world.failures[("kms", "list_aliases")] = client_error("InternalFailure")
    world.add_alias("alias/m2-dev-key", "k1")
    result = sweep(scope(), world.client, "teardown_end")
    assert any("WAF ACL" in s for s in result["skipped"]) and any(
        "KMS alias" in s for s in result["skipped"]
    )


def test_teardown_end_reports_data_instead_of_deleting_it(world):
    bucket = f"m2-dev-media-{ACCOUNT[:7]}-{HOME}"
    world.add_bucket(bucket, keys=3)
    world.ddb.append("m2-dev-table")
    result = sweep(scope(bucket_names=[bucket]), world.client, "teardown_end")
    assert len(world.buckets[bucket]) == 3
    assert {b["resource"] for b in result["blocked"]} >= {
        f"S3 bucket {bucket}",
        "DynamoDB table m2-dev-table",
    }


def test_teardown_end_deletes_empty_bucket_only(world):
    world.add_bucket(f"m2-dev-empty-{ACCOUNT[:7]}-{HOME}", keys=0)
    sweep(scope(), world.client, "teardown_end")
    assert world.buckets == {}


def test_deploy_start_with_live_deployment_only_removes_dead_stacks(world):
    live_world(world)
    result = sweep(scope(), world.client, "deploy_start")
    assert "m2-dev-Dead" not in world.stacks[HOME] and "m2-dev-CoreStack" in world.stacks[HOME]
    assert {c[2] for c in world.mutations} == {"delete_stack"}
    assert result["blocked"] == []


def test_validation_stack_itself_does_not_count_as_live(world):
    own = "m2-dev-PreDeploymentValidationStack"
    world.add_stack(HOME, own, status="CREATE_IN_PROGRESS")
    world.add_acl(HOME, "REGIONAL", "m2-dev-acl")
    sweep(scope(exclude_stacks=[own]), world.client, "deploy_start")
    assert world.waf_acls[(HOME, "REGIONAL")] == [] and own in world.stacks[HOME]
    # and without the exclusion the same stack would hide everything
    world2 = type(world)()
    world2.add_stack(HOME, own, status="CREATE_IN_PROGRESS")
    world2.add_acl(HOME, "REGIONAL", "m2-dev-acl")
    sweep(scope(), world2.client, "deploy_start")
    assert world2.waf_acls[(HOME, "REGIONAL")]


def test_deploy_start_blocks_data_with_name_and_remedy(world):
    bucket = f"m2-dev-media-{ACCOUNT[:7]}-{HOME}"
    world.add_bucket(bucket, keys=2)
    world.table_buckets["m2-dev-cold"] = {"ns": ["t1"]}
    world.vector_buckets["m2-dev-vec"] = ["i1"]
    world.ddb.append("m2-dev-table")
    world.roles.append("m2-dev-role")
    result = sweep(scope(), world.client, "deploy_start")
    resources = {b["resource"] for b in result["blocked"]}
    assert {
        f"S3 bucket {bucket}",
        "S3 Tables bucket m2-dev-cold",
        "S3 Vectors bucket m2-dev-vec",
        "DynamoDB table m2-dev-table",
        "IAM role m2-dev-role",
    } <= resources
    assert all(b["remedy"] for b in result["blocked"])
    assert (
        len(world.buckets[bucket]) == 2 and world.table_buckets and world.vector_buckets
    )  # data untouched
    message = format_blocked(result, scope())
    assert bucket in message and "m2-dev-cold" in message and len(message) <= 900


def test_deploy_start_removes_empty_stores(world):
    world.table_buckets["m2-dev-cold"] = {"ns": []}
    world.vector_buckets["m2-dev-vec"] = []
    result = sweep(scope(), world.client, "deploy_start")
    assert world.table_buckets == {} and world.vector_buckets == {} and result["blocked"] == []


def test_format_blocked_is_capped():
    result = {
        "blocked": [
            {"resource": f"resource-{i}-" + "x" * 60, "remedy": "do the thing"} for i in range(40)
        ],
        "pending": ["thing"],
    }
    message = format_blocked(result, Scope("m2", "dev"))
    assert (
        len(message) <= 900 and "more" in message and message.startswith("41 resource(s) of m2-dev")
    )


def test_unknown_phase_is_rejected(world):
    with pytest.raises(ValueError):
        sweep(scope(), world.client, "nightly")
