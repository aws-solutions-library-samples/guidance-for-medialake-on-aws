"""No two resources in one stack may share a physical name.

A physical name is an identifier AWS enforces. Two resources declaring the same one
synthesise fine and fail at deploy with "already exists" — which, when both are in the same
stack, reads like a leftover from a previous attempt rather than a collision with a sibling.
That misdirection cost two debugging cycles on a real deploy.

The bug class appeared twice while adding a SECOND cold tier to a domain that already had
one, because several names were derived from ``domain`` alone:

* the Athena workgroup — caught at synth by a targeted test;
* the Athena results BUCKET — caught only by the deploy, since a bucket name is global.

Both were correct for every domain that tiered one kind of record, and wrong the moment one
tiered two. So this checks the general property across every synthesised template rather
than the two names that happened to break.
"""

from __future__ import annotations

import json
from collections import defaultdict

from tests._app_synth import shared_app_assembly

#: ``resource type -> property holding its physical name``.
#:
#: Only types whose name AWS actually enforces as unique. Deliberately not exhaustive —
#: adding a type here is cheap and adding a wrong one produces false failures.
_NAMED = {
    "AWS::S3::Bucket": "BucketName",
    "AWS::Athena::WorkGroup": "Name",
    "AWS::Glue::Database": None,  # nested under DatabaseInput
    "AWS::DynamoDB::Table": "TableName",
    "AWS::DynamoDB::GlobalTable": "TableName",
    "AWS::SQS::Queue": "QueueName",
    "AWS::Lambda::Function": "FunctionName",
    "AWS::IAM::Role": "RoleName",
    "AWS::S3Tables::Namespace": "Namespace",
    "AWS::Athena::NamedQuery": "Name",
    "AWS::SNS::Topic": "TopicName",
}


def _physical_name(resource_type: str, properties: dict) -> str | None:
    if resource_type == "AWS::Glue::Database":
        value = properties.get("DatabaseInput", {}).get("Name")
    else:
        key = _NAMED.get(resource_type)
        value = properties.get(key) if key else None
    # Only literal strings are comparable. A token (Ref/Fn::*) is resolved by
    # CloudFormation and cannot collide by construction.
    return value if isinstance(value, str) else None


def _templates() -> list[tuple[str, dict]]:
    """Every stack template of the run's shared app synth (no ``cdk synth`` needed)."""
    templates = [
        (path.name, json.loads(path.read_text()))
        for path in sorted(shared_app_assembly().glob("*.template.json"))
    ]
    assert templates, "the shared synth produced no stack templates"
    return templates


class TestPhysicalNamesDoNotCollide:
    def test_no_two_resources_in_a_stack_share_a_physical_name(self) -> None:
        templates = _templates()

        problems: list[str] = []
        for stack_name, template in templates:
            seen: dict[tuple[str, str], list[str]] = defaultdict(list)
            for logical_id, resource in template.get("Resources", {}).items():
                resource_type = resource.get("Type")
                if resource_type not in _NAMED:
                    continue
                name = _physical_name(resource_type, resource.get("Properties", {}))
                if name is None:
                    continue
                seen[(resource_type, name)].append(logical_id)
            for (resource_type, name), ids in sorted(seen.items()):
                if len(ids) > 1:
                    problems.append(
                        f"{stack_name}: {len(ids)} x {resource_type} named {name!r} "
                        f"({', '.join(sorted(ids))})"
                    )

        assert not problems, "physical name collisions:\n" + "\n".join(problems)

    def test_bucket_names_are_unique_across_every_stack(self) -> None:
        """S3 bucket names are GLOBAL, so two stacks in one account collide too — and that
        failure names the other stack, which at least points somewhere."""
        templates = _templates()

        owners: dict[str, list[str]] = defaultdict(list)
        for stack_name, template in templates:
            # The shared assembly is a fresh synth, so every stack in it is one real
            # deployment's stack set (the old cdk.out filter on "m2-dev" is not needed).
            for logical_id, resource in template.get("Resources", {}).items():
                if resource.get("Type") != "AWS::S3::Bucket":
                    continue
                name = _physical_name("AWS::S3::Bucket", resource.get("Properties", {}))
                if name:
                    owners[name].append(f"{stack_name}:{logical_id}")

        collisions = {name: ids for name, ids in owners.items() if len(ids) > 1}
        assert not collisions, f"bucket name collisions: {collisions}"
