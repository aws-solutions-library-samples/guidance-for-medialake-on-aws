"""A fresh deploy is not refused for what is not a leftover.

The first live run of the deploy-start check refused a fresh deploy for 26 resources, none
of which stood in its way:

* five were the IAM roles of the validation stack itself, which CloudFormation had just
  created so the check could run (so no fresh deploy could ever pass);
* thirteen had been deleted with their stacks hours or days before, and were still listed
  by the tag index (Cognito user pools, VPC endpoints, an inactive ECS cluster);
* the rest were secrets their stacks retain on purpose (``RemovalPolicy.RETAIN``), which a
  teardown therefore always leaves, under names CloudFormation generated.

What still refuses a deploy is unchanged: a leftover nothing accounts for.

The check asks CloudFormation, which keeps each deleted stack's resource list for 90 days:
a resource it deleted is ``DELETE_COMPLETE`` there, one it retained is ``DELETE_SKIPPED``.
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from deployment_residue.scope import Scope

from deployment_residue import sweep

from .fakes import ACCOUNT, World, client_error

HOME = "eu-west-1"
PREFIX, ENV = "m2", "dev"
OWN = f"{PREFIX}-{ENV}-deployment-validation"
OWN_ID = f"arn:aws:cloudformation:{HOME}:{ACCOUNT}:stack/{OWN}/11111111"
DEAD_ID = f"arn:aws:cloudformation:{HOME}:{ACCOUNT}:stack/{PREFIX}-{ENV}-AuthStack/22222222"
GONE_ID = f"arn:aws:cloudformation:{HOME}:{ACCOUNT}:stack/{PREFIX}-{ENV}-AuthStack/00000000"

OWN_ROLE = f"{OWN[:25]}-ValidationResidueLambdaSe-ddlTxz7dhgqF"
OWN_POLICY = f"{OWN[:25]}-ResiduePolicy-AbCdEf"
OWN_FUNCTION = f"arn:aws:lambda:{HOME}:{ACCOUNT}:function:{OWN}-Residue"
POOL = f"arn:aws:cognito-idp:{HOME}:{ACCOUNT}:userpool/{HOME}_jNN3GNphV"
ENDPOINT = f"arn:aws:ec2:{HOME}:{ACCOUNT}:vpc-endpoint/vpce-0da69d9d64811f2db"
CLUSTER = f"arn:aws:ecs:{HOME}:{ACCOUNT}:cluster/{PREFIX}-{ENV}-pipeline-nodes"
_SECRETS = f"arn:aws:secretsmanager:{HOME}:{ACCOUNT}:secret"
SECRET = f"{_SECRETS}:ApiKeyHmacSecretA7442E33-RwwfYtE3FfLK-05kB7U"
OLD_SECRET = f"{_SECRETS}:ApiKeyHmacSecretA7442E33-7AaLCCq3Jb01-aCYAt8"
NAMED_SECRET = f"arn:aws:secretsmanager:{HOME}:{ACCOUNT}:secret:{PREFIX}-{ENV}-signing-key-AbCdEf"
QUEUE = f"arn:aws:sqs:{HOME}:{ACCOUNT}:{PREFIX}-{ENV}-graph-sync.fifo"

TAG = {"media_lake_resource_prefix": PREFIX}


def scope() -> Scope:
    return Scope(PREFIX, ENV, home_region=HOME, account=ACCOUNT, exclude_stacks=[OWN])


def own_stack(world: World) -> None:
    """The validation stack while its custom resource runs: its roles already exist."""
    world.add_stack(
        HOME,
        OWN,
        status="CREATE_IN_PROGRESS",
        resources={
            OWN_ROLE: ("ValidationResidueLambdaServiceRole", "AWS::IAM::Role"),
            f"arn:aws:iam::{ACCOUNT}:policy/{OWN_POLICY}": (
                "ResiduePolicy",
                "AWS::IAM::ManagedPolicy",
            ),
            f"{OWN}-Residue": ("ValidationResidueLambda", "AWS::Lambda::Function"),
        },
    )
    world.roles.append(OWN_ROLE)
    world.policies.append(OWN_POLICY)


def blocked(result: dict) -> list[str]:
    return [item["resource"] for item in result["blocked"]]


# ---------------------------------------------------------------------------
# The stack that runs the check
# ---------------------------------------------------------------------------


def test_the_checks_own_roles_and_policies_are_not_leftovers(world):
    own_stack(world)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == []


def test_another_role_of_the_deployment_still_refuses_the_deploy(world):
    own_stack(world)
    world.roles.append(f"{PREFIX}-{ENV}-CoreStack-SomeRole-XyZ")
    world.policies.append(f"{PREFIX}-{ENV}-some-policy")
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [
        f"IAM role {PREFIX}-{ENV}-CoreStack-SomeRole-XyZ",
        f"IAM policy {PREFIX}-{ENV}-some-policy",
    ]


def test_a_role_is_a_leftover_when_the_own_stack_cannot_be_read(world):
    """Not knowing what the stack owns must not turn into ignoring everything."""
    own_stack(world)
    world.failures[("cloudformation", "list_stack_resources")] = client_error("AccessDenied")
    result = sweep(scope(), world.client, "deploy_start")
    assert f"IAM role {OWN_ROLE}" in blocked(result)


def test_the_checks_own_tagged_resources_are_not_leftovers(world):
    """Its functions carry the prefix tag like everything else the app deploys."""
    own_stack(world)
    world.add_tagged(HOME, OWN_FUNCTION, stack_name=OWN, stack_id=OWN_ID, **TAG)
    # One the tag index lists before CloudFormation's own tags reach it.
    world.add_tagged(HOME, f"arn:aws:lambda:{HOME}:{ACCOUNT}:function:{OWN}-Residue", **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == []


# ---------------------------------------------------------------------------
# Deleted, and still in the tag index
# ---------------------------------------------------------------------------


def test_a_resource_cloudformation_deleted_is_not_a_leftover(world):
    world.deleted_stacks[HOME] = {
        DEAD_ID: {
            f"{HOME}_jNN3GNphV": "DELETE_COMPLETE",
            "vpce-0da69d9d64811f2db": "DELETE_COMPLETE",
            f"{PREFIX}-{ENV}-pipeline-nodes": "DELETE_COMPLETE",
        }
    }
    for arn in (POOL, ENDPOINT, CLUSTER):
        world.add_tagged(HOME, arn, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == []
    assert any("3 deleted resource(s)" in line for line in result["info"])


def test_each_stack_is_asked_once(world):
    world.deleted_stacks[HOME] = {DEAD_ID: {f"vpce-{i}": "DELETE_COMPLETE" for i in range(30)}}
    for i in range(30):
        arn = f"arn:aws:ec2:{HOME}:{ACCOUNT}:vpc-endpoint/vpce-{i}"
        world.add_tagged(HOME, arn, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == []
    asked = [c for c in world.calls if c[2] == "list_stack_resources" and DEAD_ID in str(c[3])]
    assert len(asked) == 1


# ---------------------------------------------------------------------------
# Retained on purpose
# ---------------------------------------------------------------------------


def test_a_secret_its_stack_retained_is_reported_and_does_not_refuse_the_deploy(world):
    """A teardown always leaves it (``RemovalPolicy.RETAIN``), under a name CloudFormation
    generated, so it cannot collide with what the new deployment creates."""
    world.deleted_stacks[HOME] = {DEAD_ID: {SECRET: "DELETE_SKIPPED"}}
    world.add_tagged(HOME, SECRET, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == []
    assert any(
        "left in place" in line and "ApiKeyHmacSecretA7442E33" in line for line in result["info"]
    )


def test_a_retained_resource_under_a_name_the_deployment_owns_refuses_the_deploy(world):
    """The new deployment would create that very name and fail halfway."""
    world.deleted_stacks[HOME] = {DEAD_ID: {NAMED_SECRET: "DELETE_SKIPPED"}}
    world.add_tagged(HOME, NAMED_SECRET, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [f"tagged resource {NAMED_SECRET}"]


def test_a_resource_a_forced_delete_skipped_is_judged_by_its_name(world):
    """``DELETE_SKIPPED`` is also what a forced delete leaves: a teardown that retries a
    ``DELETE_FAILED`` stack with ``RetainResources`` skips what would not go (seen live:
    a provider's waiter state machine, still active after its stack was gone). It is an
    orphan, not something kept on purpose, and the teardown that skipped it will not
    remove it. Stopping every later deploy for it would be a dead end, so the name
    decides: one the new deployment would ask for stops the deploy, any other is noted."""
    waiter = (
        f"arn:aws:states:{HOME}:{ACCOUNT}:stateMachine:Providerwaiterstatemachine0D8E6A62-s6sm7ALG"
    )
    function = f"arn:aws:lambda:{HOME}:{ACCOUNT}:function:{PREFIX}-{ENV}-migration-onevent"
    world.deleted_stacks[HOME] = {
        DEAD_ID: {waiter: "DELETE_SKIPPED", f"{PREFIX}-{ENV}-migration-onevent": "DELETE_SKIPPED"}
    }
    world.add_tagged(HOME, waiter, stack_id=DEAD_ID, **TAG)
    world.add_tagged(HOME, function, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [f"tagged resource {function}"]
    notes = [line for line in result["info"] if "Providerwaiterstatemachine" in line]
    assert len(notes) == 1 and "left in place by an earlier deployment" in notes[0]


def test_a_resource_that_outlived_a_stack_cloudformation_forgot_counts_as_retained(world):
    """CloudFormation forgets a deleted stack after 90 days and the tag index forgets a
    deleted resource long before that, so one still listed was left on purpose."""
    world.add_tagged(HOME, OLD_SECRET, stack_id=GONE_ID, **TAG)
    world.add_tagged(HOME, CLUSTER, stack_id=GONE_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    # The secret's name is CloudFormation's; the cluster's is one the deployment owns.
    assert blocked(result) == [f"tagged resource {CLUSTER}"]
    assert any("ApiKeyHmacSecretA7442E33-7AaLCCq3Jb01" in line for line in result["info"])


# ---------------------------------------------------------------------------
# Still a leftover
# ---------------------------------------------------------------------------


def test_a_tagged_resource_with_no_stack_still_refuses_the_deploy(world):
    """Nothing says where it came from (SQS queues carry no stack tag; a pipeline's
    resources are made at run time)."""
    world.add_tagged(HOME, QUEUE, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [f"tagged resource {QUEUE}"]


@pytest.mark.parametrize("status", ["DELETE_FAILED", "CREATE_COMPLETE", "DELETE_IN_PROGRESS"])
def test_a_resource_its_stack_did_not_finish_deleting_still_refuses_the_deploy(world, status):
    world.deleted_stacks[HOME] = {DEAD_ID: {f"{HOME}_jNN3GNphV": status}}
    world.add_tagged(HOME, POOL, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [f"tagged resource {POOL}"]


def test_a_resource_its_stack_does_not_list_still_refuses_the_deploy(world):
    world.deleted_stacks[HOME] = {DEAD_ID: {"something-else": "DELETE_COMPLETE"}}
    world.add_tagged(HOME, POOL, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [f"tagged resource {POOL}"]


def test_a_stack_that_cannot_be_read_does_not_excuse_its_resources(world):
    world.add_tagged(HOME, POOL, stack_id=DEAD_ID, **TAG)
    world.add_tagged(HOME, SECRET, stack_id=DEAD_ID, **TAG)
    world.failures[("cloudformation", "list_stack_resources")] = client_error("AccessDenied")
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [f"tagged resource {POOL}", f"tagged resource {SECRET}"]


def test_a_physical_id_that_is_only_the_tail_of_another_name_is_not_a_match(world):
    """``vpce-1`` deleted must not excuse ``vpce-11``."""
    world.deleted_stacks[HOME] = {DEAD_ID: {"vpce-1": "DELETE_COMPLETE"}}
    arn = f"arn:aws:ec2:{HOME}:{ACCOUNT}:vpc-endpoint/vpce-11"
    world.add_tagged(HOME, arn, stack_id=DEAD_ID, **TAG)
    result = sweep(scope(), world.client, "deploy_start")
    assert blocked(result) == [f"tagged resource {arn}"]


# ---------------------------------------------------------------------------
# The whole picture, through the Lambda handler
# ---------------------------------------------------------------------------

HANDLER = Path(__file__).resolve().parents[2] / "src" / "validation" / "residue" / "handler.py"
CONTEXT = SimpleNamespace(invoked_function_arn=f"arn:aws:lambda:{HOME}:{ACCOUNT}:function:f")


@pytest.fixture
def mod(monkeypatch, world: World):
    spec = importlib.util.spec_from_file_location("validation_residue_handler", HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_client", world.client)
    for key, value in {
        "RESOURCE_PREFIX": PREFIX,
        "ENVIRONMENT": ENV,
        "HOME_REGION": HOME,
        "PLATFORM_BUCKET_NAMES": "uploads,logs",
        "OWN_STACK_NAME": OWN,
    }.items():
        monkeypatch.setenv(key, value)
    return module


def torn_down_account(world: World) -> None:
    """What the first live run found: an account torn down hours before."""
    own_stack(world)
    world.add_tagged(HOME, OWN_FUNCTION, stack_name=OWN, stack_id=OWN_ID, **TAG)
    world.deleted_stacks[HOME] = {
        DEAD_ID: {
            f"{HOME}_jNN3GNphV": "DELETE_COMPLETE",
            "vpce-0da69d9d64811f2db": "DELETE_COMPLETE",
            f"{PREFIX}-{ENV}-pipeline-nodes": "DELETE_COMPLETE",
            SECRET: "DELETE_SKIPPED",
        }
    }
    for arn in (POOL, ENDPOINT, CLUSTER, SECRET):
        world.add_tagged(HOME, arn, stack_id=DEAD_ID, **TAG)
    world.add_tagged(HOME, OLD_SECRET, stack_id=GONE_ID, **TAG)


def test_a_fresh_deploy_on_a_torn_down_account_goes_ahead(mod, world):
    torn_down_account(world)
    out = mod.handler({"phase": "deploy_start"}, CONTEXT)
    assert out["status"] == "success"
    assert out["blocked_count"] == 0
    assert world.mutations == []


def test_the_log_names_what_could_not_run_and_what_was_left_on_purpose(mod, world, caplog):
    """The result line holds counts only. A class the role may not run is skipped without
    a word, which the first live run could not tell from a class that found nothing."""
    torn_down_account(world)
    world.failures[("dynamodb", "list_tables")] = client_error("AccessDeniedException")
    with caplog.at_level("INFO"):
        out = mod.handler({"phase": "deploy_start"}, CONTEXT)
    assert out["skipped_count"] == 1
    text = caplog.text
    assert "Residue sweep skipped: ['DynamoDB table']" in text
    assert "left in place by an earlier deployment" in text
    assert "3 deleted resource(s)" in text


def test_a_real_leftover_on_that_account_still_stops_the_deploy(mod, world):
    torn_down_account(world)
    world.add_tagged(HOME, QUEUE, **TAG)
    with pytest.raises(mod.ResidueBlocked) as exc:
        mod.handler({"phase": "deploy_start"}, CONTEXT)
    message = str(exc.value)
    assert "1 resource(s)" in message and QUEUE in message


def test_the_teardown_report_names_what_was_retained(world):
    """At the end of a teardown the class only reports. What the stacks retained is said
    as such, not as something the teardown failed to remove."""
    world.deleted_stacks[HOME] = {DEAD_ID: {SECRET: "DELETE_SKIPPED"}}
    world.add_tagged(HOME, SECRET, stack_id=DEAD_ID, **TAG)
    world.add_tagged(HOME, QUEUE, **TAG)
    result = sweep(scope(), world.client, "teardown_end")
    assert blocked(result) == [f"tagged resource {QUEUE}"]
    assert any("left in place" in line for line in result["info"])
