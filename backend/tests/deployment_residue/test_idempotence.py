"""A second sweep over a clean account makes zero mutating calls."""

import pytest
from deployment_residue.scope import Scope

from deployment_residue import PHASES, sweep

from .fakes import ACCOUNT

HOME = "eu-west-1"


def dirty(world):
    world.add_stack(HOME, "m2-dev-Dead", status="ROLLBACK_COMPLETE")
    world.add_acl(HOME, "REGIONAL", "m2-dev-acl", associated=["arn:x"], logging=True)
    world.add_acl("us-east-1", "CLOUDFRONT", "m2-dev-cfacl")
    world.log_groups["us-east-1"] = ["aws-waf-logs-m2-dev-edge"]
    world.certs["us-east-1"] = {
        "arn:c": {"domain": "d.example.com", "tags": {"media_lake_resource_prefix": "m2"}}
    }
    world.ssm["us-east-1"] = ["/m2/dev/edge/url"]
    world.buses[HOME] = {"m2-dev-events": {}}
    world.table_buckets["m2-dev-cold"] = {"ns": ["t"]}
    world.vector_buckets["m2-dev-vec"] = ["i"]
    world.add_alias("alias/m2-dev-key", "k1")
    world.add_bucket(f"m2-dev-empty-{ACCOUNT[:7]}-{HOME}", keys=0)
    world.cf_policies.append({"id": "p1", "name": "m2-dev-policy"})


def test_clean_account_makes_no_mutating_calls_in_any_phase(world):
    for phase in PHASES:
        sweep(Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, phase)
    assert world.mutations == []


@pytest.mark.parametrize("phase", ["teardown_end", "deploy_start"])
def test_second_sweep_after_cleanup_is_a_noop(world, phase):
    dirty(world)
    scope = Scope("m2", "dev", home_region=HOME, account=ACCOUNT)
    first = sweep(scope, world.client, phase)
    assert first["removed"]
    # the EdgeStack-less fake has nothing pending, so a re-run must find nothing
    world.calls.clear()
    second = sweep(scope, world.client, phase)
    assert world.mutations == [] and second["removed"] == []


def test_teardown_start_second_run_is_a_noop(world):
    bucket = f"m2-dev-media-{ACCOUNT[:7]}-{HOME}"
    world.add_stack(HOME, "m2-dev-Core", resources={bucket: ("B", "AWS::S3::Bucket")})
    world.add_bucket(bucket, keys=10)
    scope = Scope("m2", "dev", home_region=HOME, account=ACCOUNT)
    assert sweep(scope, world.client, "teardown_start")["removed"]
    world.calls.clear()
    assert sweep(scope, world.client, "teardown_start")["removed"] == []
    assert world.mutations == []
