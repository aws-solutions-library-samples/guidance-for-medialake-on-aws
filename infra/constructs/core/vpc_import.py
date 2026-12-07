"""Pairing the core VPC's private subnets with their availability zones.

``ec2.Vpc.from_vpc_attributes`` takes ``availability_zones`` and
``private_subnet_ids`` as two lists and pairs them **by index**. Both arrive from
SSM as CloudFormation tokens, so CDK cannot verify at synth time that they
correspond — a mismatch yields a VPC object whose subnets are attributed to the
wrong AZs, and nothing fails until something schedules into it.

Twelve service stacks each carried a copy of::

    availability_zones=[f"{self.region}a", f"{self.region}b"],
    private_subnet_ids=[Fn.select(0, subnets), Fn.select(1, subnets)],

which had two defects:

* It **assumed AZ names.** ``<region>a`` / ``<region>b`` are per-account aliases
  for physical zones; an account is not guaranteed to have either, and the
  alias-to-zone mapping differs between accounts. Nothing tied ``Fn.select(0)``
  to ``<region>a`` beyond hope.
* It **used two of three subnets.** ``CoreStack`` builds the VPC with
  ``max_azs=VPC.AZ_COUNT`` (3), so every VPC-attached Lambda ran with two-thirds
  of the intended AZ coverage.

Both are fixed by ``CoreStack`` publishing each private subnet's AZ in the **same
order** as the subnet ids, so the pairing holds by construction, and by reading
every entry. This module is the single place that does it.

How many entries there are is per deployment: a Media Lake-created VPC has
``VPC.AZ_COUNT`` (3), an existing VPC has the 2 or 3 private subnets its config
lists (existing-VPC design), and the model
network has one subnet per private-subnet AZ. ``app.py`` registers the count per
``{prefix}-{env}`` with :func:`register_subnet_count` before it creates that
environment's stacks, so producer and consumers read one number.
"""

from __future__ import annotations

from typing import Any

from aws_cdk import Fn
from aws_cdk import aws_ssm as ssm

from constants import VPC, SSMPaths
from constructs import Construct

_SUBNET_COUNTS: dict[tuple[str, str], int] = {}


def register_subnet_count(*, resource_prefix: str, environment: str, count: int) -> None:
    """Record how many private (and model) subnets ``{prefix}-{env}`` has."""
    if count < 1:
        raise ValueError(f"subnet count must be positive, got {count}")
    _SUBNET_COUNTS[(resource_prefix, environment)] = count


def subnet_count(*, resource_prefix: str, environment: str) -> int:
    """The registered subnet count, or ``VPC.AZ_COUNT`` for a Media Lake-created VPC."""
    return _SUBNET_COUNTS.get((resource_prefix, environment), VPC.AZ_COUNT)


def core_vpc_subnet_attributes(
    scope: Construct, *, resource_prefix: str, environment: str
) -> dict[str, Any]:
    """The ``availability_zones`` / ``private_subnet_ids`` pair for the core VPC.

    Spread into :meth:`ec2.Vpc.from_vpc_attributes`::

        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **core_vpc_subnet_attributes(
                self, resource_prefix=resource_prefix, environment=environment,
        )

    Creates no resources: SSM lookups become CloudFormation dynamic references, so
    adopting this changes no logical id.
    """
    private_subnet_ids_csv = ssm.StringParameter.value_for_string_parameter(
        scope, SSMPaths.core_private_subnet_ids(resource_prefix, environment)
    )
    private_subnet_azs_csv = ssm.StringParameter.value_for_string_parameter(
        scope, SSMPaths.core_private_subnet_azs(resource_prefix, environment)
    )

    # assumed_length is required: Fn.split returns an unresolved token, and
    # from_vpc_attributes needs a list whose length is known at synth time.
    # CoreStack reads the same registered count, so producer and consumer cannot
    # drift.
    n = subnet_count(resource_prefix=resource_prefix, environment=environment)
    subnet_ids = Fn.split(",", private_subnet_ids_csv, n)
    subnet_azs = Fn.split(",", private_subnet_azs_csv, n)

    return {
        # Index-aligned by construction: CoreStack emits both lists from the same
        # ordered vpc.private_subnets.
        "availability_zones": [Fn.select(i, subnet_azs) for i in range(n)],
        "private_subnet_ids": [Fn.select(i, subnet_ids) for i in range(n)],
    }


def core_model_subnet_attributes(
    scope: Construct, *, resource_prefix: str, environment: str
) -> dict[str, Any]:
    """The isolated runtime-model network published by ``CoreStack``.

    Returns ``subnet_ids``, ``availability_zones`` and ``route_table_ids`` (three
    index-aligned lists of tokens, one per model subnet) and
    ``security_group_id``. A consumer typically rebuilds each subnet with
    ``ec2.Subnet.from_subnet_attributes(subnet_id=..., availability_zone=...,
    route_table_id=...)``, attaches its restricted S3 gateway endpoint to
    ``route_table_ids`` and places SageMaker models / Lambdas in ``subnet_ids``
    with ``security_group_id``.

    Like :func:`core_vpc_subnet_attributes` this creates no resources: each read is
    a CloudFormation dynamic reference resolved at deploy time.
    """

    # One model subnet per private-subnet AZ, created or supplied, so the model
    # lists have the registered count too.
    n = subnet_count(resource_prefix=resource_prefix, environment=environment)

    def _csv(parameter_name: str) -> list[str]:
        value = ssm.StringParameter.value_for_string_parameter(scope, parameter_name)
        parts = Fn.split(",", value, n)
        return [Fn.select(i, parts) for i in range(n)]

    return {
        # Index-aligned by construction: CoreStack emits all three lists from the
        # same ordered model subnet selection.
        "subnet_ids": _csv(SSMPaths.core_model_subnet_ids(resource_prefix, environment)),
        "availability_zones": _csv(SSMPaths.core_model_subnet_azs(resource_prefix, environment)),
        "route_table_ids": _csv(SSMPaths.core_model_route_table_ids(resource_prefix, environment)),
        "security_group_id": ssm.StringParameter.value_for_string_parameter(
            scope, SSMPaths.core_model_sg_id(resource_prefix, environment)
        ),
    }
