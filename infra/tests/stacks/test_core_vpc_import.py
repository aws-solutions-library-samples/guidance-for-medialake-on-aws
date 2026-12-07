"""Core VPC import — AZ/subnet pairing and coverage.

``ec2.Vpc.from_vpc_attributes`` pairs ``availability_zones`` with
``private_subnet_ids`` **by index**, and both arrive from SSM as CloudFormation
tokens, so nothing verifies the correspondence at synth time. Twelve service
stacks each carried a copy of::

    availability_zones=[f"{self.region}a", f"{self.region}b"],
    private_subnet_ids=[Fn.select(0, subnets), Fn.select(1, subnets)],

which assumed AZ **names** (``<region>a`` is a per-account alias, not a
guarantee) and used two of the three subnets ``CoreStack`` actually creates.

These tests pin the two halves of the fix: ``CoreStack`` publishes the AZ of each
private subnet in the same order as the subnet ids, and consumers read all
``VPC.AZ_COUNT`` of them through one shared helper.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import VPC, SSMPaths
from stacks.core_stack import CoreStack, CoreStackProps

_STACKS_DIR = pathlib.Path(__file__).resolve().parents[2] / "stacks"


@pytest.fixture(scope="module")
def core_template() -> Template:
    app = App()
    stack = CoreStack(
        app,
        "Core-dev",
        props=CoreStackProps(environment="dev", resource_prefix="mlake"),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def _param_by_name(template: Template, suffix: str) -> dict:
    for res in template.find_resources("AWS::SSM::Parameter").values():
        if str(res["Properties"].get("Name", "")).endswith(suffix):
            return res["Properties"]
    raise AssertionError(f"no SSM parameter ending in {suffix!r}")


class TestCoreStackPublishesTheAzList:
    def test_the_az_parameter_exists(self, core_template):
        props = _param_by_name(core_template, "/core/private-subnet-azs")
        assert props["Type"] == "String"

    def test_path_matches_the_shared_constant(self):
        assert SSMPaths.core_private_subnet_azs("mlake", "dev").endswith("/core/private-subnet-azs")

    def test_it_has_one_entry_per_private_subnet(self, core_template):
        """Index pairing only holds if the two lists are the same length.

        CDK resolves AZ names from context at synth, so without account context the
        value is a literal CSV of placeholder zones (``dummy1a,...``) rather than a
        ``Fn::Join``; a real deploy bakes in the account's actual zones. Either way
        the entry COUNT is what the pairing depends on.
        """

        def entries(value) -> int:
            if isinstance(value, str):
                return len(value.split(","))
            assert "Fn::Join" in value, f"unexpected CSV shape: {value!r}"
            # Fn::Join interleaves the separator, so count the real members.
            return sum(1 for m in value["Fn::Join"][1] if m != ",")

        azs = _param_by_name(core_template, "/core/private-subnet-azs")["Value"]
        ids = _param_by_name(core_template, "/core/private-subnet-ids")["Value"]
        assert entries(azs) == VPC.AZ_COUNT
        assert entries(ids) == VPC.AZ_COUNT

    def test_the_azs_are_emitted_from_the_same_ordered_subnet_list(self):
        """Order is the whole contract, and it is a source-level property.

        Both parameters must be built by iterating the same ``vpc.private_subnets``,
        because that is what makes index *i* of one list correspond to index *i* of
        the other. The synthesized template cannot show this — AZ names resolve to
        literals — so it is asserted against the source.
        """
        source = (_STACKS_DIR / "core_stack.py").read_text(encoding="utf-8")
        assert "s.subnet_id for s in vpc.private_subnets" in source
        assert "s.availability_zone for s in vpc.private_subnets" in source


class TestEveryStackUsesTheSharedHelper:
    """The pattern must not survive anywhere, including in stacks added later.

    Scans **stacks and constructs**. The first version of this test scanned only
    ``infra/stacks/*.py`` and therefore missed
    ``constructs/domain/models_service.py``, which carried its own copy spelled
    ``self._stack.region`` — its Lambdas were still on two subnets after a real
    deploy, which is how the gap was found.
    """

    @staticmethod
    def _sources() -> list[pathlib.Path]:
        return [
            *_STACKS_DIR.glob("*.py"),
            *(_STACKS_DIR.parent / "constructs").rglob("*.py"),
        ]

    def test_no_source_hardcodes_region_suffixed_azs(self):
        offenders = []
        for path in self._sources():
            # vpc_import.py documents the old pattern in its module docstring.
            if path.name == "vpc_import.py":
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r'\{(?:self|self\._stack|Stack\.of\(self\))\.region\}[ab]"', text):
                offenders.append(str(path.relative_to(_STACKS_DIR.parent)))
        assert offenders == [], (
            "these sources still assume AZ names instead of reading the published "
            f"AZ list: {offenders}"
        )

    def test_every_vpc_import_goes_through_the_helper(self):
        offenders = []
        for path in self._sources():
            # CoreStack is the producer: in existing-VPC mode it imports the customer
            # VPC from its own deploy-time lookup and publishes what the helper reads.
            if path.name == "core_stack.py":
                continue
            text = path.read_text(encoding="utf-8")
            if "from_vpc_attributes" not in text:
                continue
            if "core_vpc_subnet_attributes" not in text:
                offenders.append(str(path.relative_to(_STACKS_DIR.parent)))
        assert offenders == [], (
            f"these sources reconstruct the VPC without the shared helper: {offenders}"
        )

    def test_the_helper_reads_all_configured_azs(self):
        """Using a subset silently halves a Lambda's AZ coverage."""
        from constructs.core import core_vpc_subnet_attributes

        app = App()
        stack = CoreStack(
            app,
            "Probe-dev",
            props=CoreStackProps(environment="dev", resource_prefix="mlake"),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        attrs = core_vpc_subnet_attributes(stack, resource_prefix="mlake", environment="dev")
        assert len(attrs["availability_zones"]) == VPC.AZ_COUNT
        assert len(attrs["private_subnet_ids"]) == VPC.AZ_COUNT

    def test_more_than_two_azs_are_configured(self):
        """If this ever drops to 2 the old code would have been equivalent."""
        assert VPC.AZ_COUNT >= 3


class TestRegisteredSubnetCount:
    """An existing VPC has 2 or 3 private subnets.

    ``app.py`` registers the count per ``{prefix}-{env}`` before creating stacks; the
    helpers read that, and fall back to ``VPC.AZ_COUNT`` for a created VPC.
    """

    def test_default_is_the_created_vpc_count(self):
        from constructs.core.vpc_import import subnet_count

        assert subnet_count(resource_prefix="nobody", environment="dev") == VPC.AZ_COUNT

    def test_registered_count_drives_both_helpers(self):
        from aws_cdk import Stack

        from constructs.core.vpc_import import (
            core_model_subnet_attributes,
            core_vpc_subnet_attributes,
            register_subnet_count,
        )

        register_subnet_count(resource_prefix="twoaz", environment="dev", count=2)
        stack = Stack(
            App(), "Consumer", env=Environment(account="123456789012", region="us-east-1")
        )
        vpc = core_vpc_subnet_attributes(stack, resource_prefix="twoaz", environment="dev")
        model = core_model_subnet_attributes(stack, resource_prefix="twoaz", environment="dev")
        assert len(vpc["private_subnet_ids"]) == len(vpc["availability_zones"]) == 2
        assert len(model["subnet_ids"]) == len(model["route_table_ids"]) == 2

    def test_counts_are_per_environment(self):
        from constructs.core.vpc_import import register_subnet_count, subnet_count

        register_subnet_count(resource_prefix="multi", environment="dev", count=2)
        register_subnet_count(resource_prefix="multi", environment="prod", count=3)
        assert subnet_count(resource_prefix="multi", environment="dev") == 2
        assert subnet_count(resource_prefix="multi", environment="prod") == 3

    def test_rejects_a_non_positive_count(self):
        from constructs.core.vpc_import import register_subnet_count

        with pytest.raises(ValueError):
            register_subnet_count(resource_prefix="x", environment="dev", count=0)
