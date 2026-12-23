"""S3 emptying (batches, prefixes, budget) and service-level edge cases."""

import time

from botocore.exceptions import EndpointConnectionError
from deployment_residue.classes import empty_bucket
from deployment_residue.scope import Scope

from deployment_residue import classes, sweep

from .fakes import ACCOUNT, client_error

HOME = "eu-west-1"


def scope(**kw):
    return Scope("m2", "dev", home_region=HOME, account=ACCOUNT, **kw)


def test_empty_bucket_batches_of_1000_per_top_level_prefix(world):
    world.add_bucket("b", keys=2500, prefixes=("a/", "b/", "c/", ""))
    result = empty_bucket(world.client("s3", HOME), "b", time.monotonic() + 60)
    assert result == {"deleted": 2500, "complete": True, "errors": []}
    assert world.buckets["b"] == []
    sizes = [len(c[3]["Delete"]["Objects"]) for c in world.calls if c[2] == "delete_objects"]
    assert max(sizes) <= 1000 and sum(sizes) == 2500


def test_empty_bucket_stops_when_deadline_passed(world):
    world.add_bucket("b", keys=50)
    result = empty_bucket(world.client("s3", HOME), "b", time.monotonic() - 1)
    assert result["complete"] is False and result["deleted"] == 0 and len(world.buckets["b"]) == 50


def test_budget_exhaustion_is_pending_not_an_error(world, monkeypatch):
    bucket = f"m2-dev-media-{ACCOUNT[:7]}-{HOME}"
    world.add_stack(HOME, "m2-dev-Core", resources={bucket: ("B", "AWS::S3::Bucket")})
    world.add_bucket(bucket, keys=10)
    monkeypatch.setattr(
        classes,
        "empty_bucket",
        lambda s3, name, deadline: {"deleted": 4, "complete": False, "errors": []},
    )
    result = sweep(scope(), world.client, "teardown_start")
    assert (
        any("emptying" in p and bucket in p for p in result["pending"]) and result["blocked"] == []
    )


def test_delete_errors_are_blocked_with_a_code(world, monkeypatch):
    bucket = f"m2-dev-media-{ACCOUNT[:7]}-{HOME}"
    world.add_stack(HOME, "m2-dev-Core", resources={bucket: ("B", "AWS::S3::Bucket")})
    world.add_bucket(bucket, keys=2)
    monkeypatch.setattr(
        classes,
        "empty_bucket",
        lambda s3, name, deadline: {
            "deleted": 0,
            "complete": True,
            "errors": [{"Code": "AccessDenied"}],
        },
    )
    result = sweep(scope(), world.client, "teardown_start")
    assert "AccessDenied" in result["blocked"][0]["remedy"]


def test_only_listed_platform_buckets_are_candidates(world):
    listed, unlisted = f"m2-dev-media-{ACCOUNT[:7]}-{HOME}", f"m2-dev-extra-{ACCOUNT[:7]}-{HOME}"
    world.add_bucket(listed, keys=0)
    world.add_bucket(unlisted, keys=0)
    sweep(scope(bucket_names=[listed]), world.client, "teardown_end")
    assert unlisted in world.buckets and listed not in world.buckets


def test_unsupported_eventsv2_region_is_treated_as_absent(world):
    world.failures[("eventbridgev2", "list_event_buses")] = EndpointConnectionError(
        endpoint_url="https://events.example"
    )
    result = sweep(scope(), world.client, "deploy_start")
    assert result["blocked"] == [] and result["skipped"] == []


def test_access_denied_goes_to_skipped_and_other_classes_still_run(world):
    world.failures[("wafv2", "list_web_acls")] = client_error("AccessDeniedException")
    world.add_alias("alias/m2-dev-key", "k1")
    result = sweep(scope(), world.client, "deploy_start")
    assert "WAF ACL" in result["skipped"] and world.aliases == {}


def test_revoking_bus_is_pending_at_teardown_end(world):
    world.buses[HOME] = {"m2-dev-events": {"revoking": True}}
    result = sweep(scope(), world.client, "teardown_end")
    assert result["pending"] == ["EventsV2 bus m2-dev-events"] and result["blocked"] == []


def test_revoking_bus_blocks_deploy_after_waiting(world, monkeypatch):
    world.buses[HOME] = {"m2-dev-events": {"revoking": True}}
    sleeps = []
    monkeypatch.setattr(classes, "_sleep", lambda s: sleeps.append(s))
    result = sweep(scope(), world.client, "deploy_start", bus_wait_seconds=0)
    assert "redeploy" in result["blocked"][0]["remedy"] and sleeps == []


def test_bus_that_finishes_revoking_during_the_wait_is_removed(world, monkeypatch):
    world.buses[HOME] = {"m2-dev-events": {"revoking": True}}

    def finish(seconds):
        world.buses[HOME]["m2-dev-events"]["revoking"] = False

    monkeypatch.setattr(classes, "_sleep", finish)
    result = sweep(scope(), world.client, "deploy_start", bus_wait_seconds=60)
    assert result["blocked"] == [] and world.buses[HOME] == {}


def test_acm_and_tagged_skip_while_another_env_of_the_prefix_is_live(world):
    world.add_stack(HOME, "m2-prod-Core")
    world.certs[HOME] = {
        "arn:c": {"domain": "d.example.com", "tags": {"media_lake_resource_prefix": "m2"}}
    }
    result = sweep(scope(), world.client, "teardown_end")
    assert world.certs[HOME] and any("ACM certificates skipped" in i for i in result["info"])
    assert "get_resources" not in world.names()


def test_cloudfront_policy_in_use_is_kept(world):
    world.cf_policies = [
        {"id": "p1", "name": "m2-dev-policy"},
        {"id": "p2", "name": "m2-dev-other"},
    ]
    world.distributions = [{"DefaultCacheBehavior": {"CachePolicyId": "p1"}}]
    sweep(scope(), world.client, "teardown_end")
    assert [p["id"] for p in world.cf_policies] == ["p1"]


def test_cloudfront_waf_acl_pinned_by_distribution_is_blocked(world):
    world.add_acl("us-east-1", "CLOUDFRONT", "m2-dev-cfacl")
    arn = world.waf_acls[("us-east-1", "CLOUDFRONT")][0]["ARN"]
    world.distributions = [{"Id": "DIST1", "WebACLId": arn}]
    result = sweep(scope(), world.client, "deploy_start")
    assert world.waf_acls[("us-east-1", "CLOUDFRONT")] and "DIST1" in result["blocked"][0]["remedy"]
