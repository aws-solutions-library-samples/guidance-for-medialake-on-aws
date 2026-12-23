"""Home region vs us-east-1: which clients are used for which class."""

from deployment_residue.scope import Scope

from deployment_residue import sweep

from .fakes import ACCOUNT

HOME = "eu-west-1"


def edge_world(world, tag=HOME, edge_stack=True):
    if edge_stack:
        world.add_stack("us-east-1", "m2-dev-EdgeStack", tags={"media_lake_home_region": tag})
    world.add_acl("us-east-1", "CLOUDFRONT", "m2-dev-cfacl")
    world.add_acl(HOME, "REGIONAL", "m2-dev-regacl")
    world.log_groups["us-east-1"] = ["aws-waf-logs-m2-dev-edge"]
    world.certs["us-east-1"] = {
        "arn:c": {"domain": "d.example.com", "tags": {"media_lake_resource_prefix": "m2"}}
    }
    world.ssm["us-east-1"] = ["/m2/dev/edge/url", "/m2/dev/other/keep"]
    return world


def test_edge_classes_use_us_east_1_clients(world):
    edge_world(world, edge_stack=False)
    sweep(Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, "teardown_end")
    mutating_regions = {(c[0], c[1]) for c in world.mutations}
    for service in ("wafv2", "acm", "ssm", "logs"):
        assert (service, "us-east-1") in mutating_regions, service
    assert ("wafv2", HOME) in mutating_regions  # the regional ACL stays in the home region
    assert world.ssm["us-east-1"] == ["/m2/dev/other/keep"]  # only /edge/ is ours to remove
    assert ("cloudformation", "us-east-1") in {(c[0], c[1]) for c in world.calls}


def test_edge_stack_is_deleted_first_and_defers_edge_resources(world):
    edge_world(world)
    result = sweep(
        Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, "teardown_end"
    )
    assert ("cloudformation", "us-east-1", "delete_stack") in {c[:3] for c in world.mutations}
    assert world.waf_acls[
        ("us-east-1", "CLOUDFRONT")
    ]  # not touched while the EdgeStack still exists
    assert world.certs["us-east-1"] and world.ssm["us-east-1"]
    assert any("m2-dev-EdgeStack" in p for p in result["pending"])


def test_foreign_home_tag_edge_stack_and_edge_resources_are_skipped(world):
    edge_world(world, tag="ap-southeast-2")
    result = sweep(
        Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, "deploy_start"
    )
    assert "m2-dev-EdgeStack" in world.stacks["us-east-1"]
    assert [m for m in world.mutations if m[1] == "us-east-1"] == []
    assert any("belongs to home region ap-southeast-2" in i for i in result["info"])


def test_untagged_live_edge_stack_is_not_ours(world):
    world.add_stack("us-east-1", "m2-dev-EdgeStack", tags={})
    sweep(Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, "teardown_end")
    assert "m2-dev-EdgeStack" in world.stacks["us-east-1"]


def test_us_east_1_home_uses_a_single_region(world):
    world.add_stack("us-east-1", "m2-dev-Old", status="ROLLBACK_COMPLETE")
    world.add_acl("us-east-1", "CLOUDFRONT", "m2-dev-cfacl")
    world.log_groups["us-east-1"] = ["aws-waf-logs-m2-dev-edge"]
    sweep(
        Scope("m2", "dev", home_region="us-east-1", account=ACCOUNT), world.client, "teardown_end"
    )
    assert {c[1] for c in world.calls} == {"us-east-1"}
    assert not world.waf_acls[("us-east-1", "CLOUDFRONT")] and not world.stacks["us-east-1"]


def test_dead_edge_stack_with_foreign_tag_is_still_removed(world):
    world.add_stack(
        "us-east-1",
        "m2-dev-EdgeStack",
        status="ROLLBACK_COMPLETE",
        tags={"media_lake_home_region": "ap-southeast-2"},
    )
    sweep(Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, "deploy_start")
    assert "m2-dev-EdgeStack" not in world.stacks["us-east-1"]
