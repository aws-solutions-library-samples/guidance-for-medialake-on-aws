"""Dependency order inside a class."""

from deployment_residue.scope import Scope

from deployment_residue import sweep

from .fakes import ACCOUNT

HOME = "eu-west-1"


def scope():
    return Scope("m2", "dev", home_region=HOME, account=ACCOUNT)


def index(world, name, **match):
    for i, c in enumerate(world.calls):
        if c[2] == name and all(c[3].get(k) == v for k, v in match.items()):
            return i
    raise AssertionError(f"{name} not called")


def test_waf_disassociate_then_logging_then_acl(world):
    world.add_acl(HOME, "REGIONAL", "m2-dev-acl", associated=["arn:aws:apigateway:x"], logging=True)
    sweep(scope(), world.client, "teardown_end")
    assert (
        index(world, "disassociate_web_acl")
        < index(world, "delete_logging_configuration")
        < index(world, "delete_web_acl")
    )
    assert world.waf_acls[(HOME, "REGIONAL")] == []


def test_waf_optimistic_lock_is_retried(world):
    from .fakes import client_error

    world.add_acl(HOME, "REGIONAL", "m2-dev-acl")
    attempts = {"n": 0}
    original = world._wafv2_delete_web_acl

    def flaky(region, **kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise client_error("WAFOptimisticLockException")
        return original(region, **kw)

    world._wafv2_delete_web_acl = flaky
    result = sweep(scope(), world.client, "teardown_end")
    assert attempts["n"] == 2 and "WAF ACL m2-dev-acl (REGIONAL)" in result["removed"]
    assert (
        world.names(service="wafv2", prefix="get_web_acl").count("get_web_acl") == 2
    )  # fresh LockToken each time


def test_tables_then_namespaces_then_bucket(world):
    world.table_buckets["m2-dev-cold"] = {"ns": ["t1", "t2"]}
    sweep(scope(), world.client, "teardown_end")
    assert (
        index(world, "delete_table")
        < index(world, "delete_namespace")
        < index(world, "delete_table_bucket")
    )
    assert world.table_buckets == {}


def test_indexes_then_vector_bucket(world):
    world.vector_buckets["m2-dev-vec"] = ["i1", "i2"]
    sweep(scope(), world.client, "teardown_end")
    assert index(world, "delete_index") < index(world, "delete_vector_bucket")


def test_alias_before_key_and_key_only_at_teardown_end(world):
    world.add_alias("alias/m2-dev-key", "k1")
    sweep(scope(), world.client, "teardown_end")
    assert index(world, "delete_alias") < index(world, "schedule_key_deletion")
    assert world.keys["k1"]["KeyState"] == "PendingDeletion"


def test_key_never_scheduled_at_deploy_start(world):
    world.add_alias("alias/m2-dev-key", "k1")
    sweep(scope(), world.client, "deploy_start")
    assert world.aliases == {} and world.keys["k1"]["KeyState"] == "Enabled"
    assert "schedule_key_deletion" not in world.names()


def test_aws_managed_key_is_not_scheduled(world):
    world.add_alias("alias/m2-dev-key", "k1", manager="AWS")
    sweep(scope(), world.client, "teardown_end")
    assert "schedule_key_deletion" not in world.names()
