"""Two prefixes (and two envs) in one account: foreign names get zero mutating calls."""

import pytest
from deployment_residue.scope import Scope

from deployment_residue import PHASES, scan, sweep

from .fakes import ACCOUNT

HOME = "eu-west-1"
FOREIGN = ["m2cv6-dev-core", "m21-dev-core", "m2-dev2-core", "m2-prod-core"]


def foreign_world(world):
    for i, n in enumerate(FOREIGN):
        world.add_stack(HOME, f"{n}-Stack", status="ROLLBACK_COMPLETE")
        world.add_stack(
            "us-east-1",
            f"{n}-EdgeStack",
            status="CREATE_COMPLETE",
            tags={"media_lake_home_region": HOME},
        )
        world.add_acl(HOME, "REGIONAL", f"{n}-acl", associated=["arn:api"], logging=True)
        world.add_acl("us-east-1", "CLOUDFRONT", f"{n}-cfacl")
        world.log_groups.setdefault("us-east-1", []).append(f"aws-waf-logs-{n}-x")
        if (
            n.split("-")[0] != "m2"
        ):  # ACM is tagged by prefix only: other envs of m2 cannot be told apart
            world.certs.setdefault("us-east-1", {})[f"arn:cert{i}"] = {
                "domain": "x.example.com",
                "tags": {"media_lake_resource_prefix": n.split("-")[0]},
            }
        world.ssm.setdefault("us-east-1", []).append(
            f"/{n.split('-')[0]}/{n.split('-')[1]}/edge/url"
        )
        world.buses.setdefault(HOME, {})[f"{n}-events"] = {}
        world.table_buckets[f"{n}-cold"] = {"ns": ["t1"]}
        world.vector_buckets[f"{n}-vec"] = ["i1"]
        world.add_alias(f"alias/{n}-key", f"key{i}")
        world.add_bucket(f"{n}-media-{ACCOUNT[:7]}-{HOME}", keys=5)
        world.ddb.append(f"{n}-table")
        world.roles.append(f"{n}-role")
        world.cf_policies.append({"id": f"p{i}", "name": f"{n}-policy"})
    return world


@pytest.mark.parametrize("phase", PHASES)
def test_foreign_prefixes_and_envs_get_zero_mutating_calls(world, phase):
    foreign_world(world)
    scope = Scope("m2", "dev", home_region=HOME, account=ACCOUNT)
    result = sweep(scope, world.client, phase)
    assert world.mutations == []
    assert result["blocked"] == [] and result["pending"] == []
    assert result["removed"] == []


def test_scan_never_mutates_even_for_owned_names(world):
    world.add_stack(HOME, "m2-dev-Stack", status="ROLLBACK_COMPLETE")
    world.add_acl(HOME, "REGIONAL", "m2-dev-acl")
    result = scan(
        Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, "teardown_end"
    )
    assert world.mutations == []
    assert any("m2-dev-Stack" in r for r in result["wouldRemove"])


def test_owned_names_are_removed_next_to_foreign_ones(world):
    foreign_world(world)
    world.add_acl(HOME, "REGIONAL", "m2-dev-acl")
    sweep(Scope("m2", "dev", home_region=HOME, account=ACCOUNT), world.client, "teardown_end")
    assert [
        a["Name"] for a in world.waf_acls[(HOME, "REGIONAL")] if a["Name"].startswith("m2-dev-")
    ] == []
    assert len(world.waf_acls[(HOME, "REGIONAL")]) == len(FOREIGN)
