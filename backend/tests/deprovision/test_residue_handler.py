"""The deprovision residue Lambda: the ``isComplete`` handler of the async provider.

Only Delete sweeps (``teardown_start``). A poll with work left answers
``IsComplete`` false, a blocker raises, and the sweep is stateless so a later poll
resumes. Uses the in-memory AWS fake of the ``deployment_residue`` tests; no boto3
client is created.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[2]
LAYER_PYTHON = BACKEND / "src" / "deployment_residue" / "python"
if str(LAYER_PYTHON) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # the fakes use postponed annotations only; harmless
    spec.loader.exec_module(module)
    return module


fakes = _load(
    "residue_fakes_for_deprovision", BACKEND / "tests" / "deployment_residue" / "fakes.py"
)
World, ACCOUNT = fakes.World, fakes.ACCOUNT

HANDLER = BACKEND / "src" / "deprovision" / "residue" / "handler.py"
HOME = "eu-west-1"
PREFIX, ENV = "m2", "dev"
OWN_STACK = f"{PREFIX}-{ENV}-DeprovisionStack"
CONTEXT = SimpleNamespace(invoked_function_arn=f"arn:aws:lambda:{HOME}:{ACCOUNT}:function:f")
BUCKET = f"{PREFIX}-{ENV}-media-{ACCOUNT[:7]}-{HOME}"


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def mod(monkeypatch, world: World):
    module = _load("deprovision_residue_handler", HANDLER)
    monkeypatch.setattr(module, "_client", world.client)
    for key, value in {
        "RESOURCE_PREFIX": PREFIX,
        "ENVIRONMENT": ENV,
        "HOME_REGION": HOME,
        "PLATFORM_BUCKET_NAMES": "media,logs",
        "TABLE_BUCKET_NAME": f"{PREFIX}-{ENV}-cold",
        "VECTOR_BUCKET_NAME": f"{PREFIX}-{ENV}-vec",
        "OWN_STACK_NAME": OWN_STACK,
        "RESIDUE_BUDGET_SECONDS": "600",
    }.items():
        monkeypatch.setenv(key, value)
    return module


def _live(world: World, policy: str | None = "Delete", keys: int = 30) -> None:
    bucket_res: dict = {"Type": "AWS::S3::Bucket"}
    if policy:
        bucket_res["DeletionPolicy"] = policy
    world.add_stack(
        HOME,
        f"{PREFIX}-{ENV}-CoreStack",
        resources={BUCKET: ("MediaBucket", "AWS::S3::Bucket")},
        template={"Resources": {"MediaBucket": bucket_res}},
    )
    world.add_bucket(BUCKET, keys=keys)


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_create_and_update_are_complete_without_any_call(mod, world, request_type):
    assert mod.handler({"RequestType": request_type}, CONTEXT) == {"IsComplete": True}
    assert world.calls == []


def test_delete_with_nothing_to_do_is_complete(mod, world):
    assert mod.handler({"RequestType": "Delete"}, CONTEXT) == {"IsComplete": True}
    assert world.mutations == []


def test_delete_empties_the_bucket_and_tables_but_deletes_no_bucket(mod, world):
    _live(world)
    world.table_buckets[f"{PREFIX}-{ENV}-cold"] = {"ns": ["t1"]}
    world.vector_buckets[f"{PREFIX}-{ENV}-vec"] = ["i1"]

    assert mod.handler({"RequestType": "Delete"}, CONTEXT) == {"IsComplete": True}

    assert world.buckets[BUCKET] == []
    assert world.table_buckets == {f"{PREFIX}-{ENV}-cold": {}}
    assert world.vector_buckets == {f"{PREFIX}-{ENV}-vec": []}
    assert not {"delete_bucket", "delete_table_bucket", "delete_vector_bucket"} & set(world.names())


def test_pending_work_answers_not_complete_and_a_later_poll_resumes(mod, world, monkeypatch):
    _live(world)

    monkeypatch.setenv("RESIDUE_BUDGET_SECONDS", "0")
    assert mod.handler({"RequestType": "Delete"}, CONTEXT) == {"IsComplete": False}
    assert len(world.buckets[BUCKET]) == 30  # nothing lost, nothing half-done to undo

    monkeypatch.setenv("RESIDUE_BUDGET_SECONDS", "600")
    assert mod.handler({"RequestType": "Delete"}, CONTEXT) == {"IsComplete": True}
    assert world.buckets[BUCKET] == []

    world.calls.clear()  # a poll after completion changes nothing
    assert mod.handler({"RequestType": "Delete"}, CONTEXT) == {"IsComplete": True}
    assert world.mutations == []


def test_blocked_raises_a_short_message_naming_the_resource(mod, world):
    _live(world)
    world._s3_delete_objects = lambda region, Bucket, Delete: {  # noqa: SLF001
        "Errors": [{"Code": "AccessDenied"}]
    }

    with pytest.raises(mod.ResidueBlocked) as exc:
        mod.handler({"RequestType": "Delete"}, CONTEXT)

    assert BUCKET in str(exc.value) and len(str(exc.value)) <= 900


def test_retain_bucket_is_never_emptied(mod, world):
    _live(world, policy="Retain")

    assert mod.handler({"RequestType": "Delete"}, CONTEXT) == {"IsComplete": True}

    assert len(world.buckets[BUCKET]) == 30
    assert "delete_objects" not in world.names()


def test_own_stack_does_not_count_as_a_live_deployment(mod, world):
    world.add_stack(HOME, OWN_STACK, status="DELETE_IN_PROGRESS")
    world.add_stack(HOME, f"{PREFIX}-{ENV}-Dead", status="ROLLBACK_COMPLETE")

    assert mod.handler({"RequestType": "Delete"}, CONTEXT) == {"IsComplete": True}

    assert f"{PREFIX}-{ENV}-Dead" not in world.stacks[HOME]
    assert OWN_STACK in world.stacks[HOME]
