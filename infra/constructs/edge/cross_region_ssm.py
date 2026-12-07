"""Read an SSM parameter that lives in another region, at deploy time.

``ssm.StringParameter.value_for_string_parameter`` compiles to a template parameter
CloudFormation resolves in the STACK'S OWN region, so it cannot see a parameter
written in us-east-1 by ``EdgeStack`` when the consuming stack deploys elsewhere.

* Same region: returns the ordinary ``AWS::SSM::Parameter::Value<String>`` reference,
  which re-resolves on every deploy. No custom resource.
* Other region: an ``AwsCustomResource`` calls ``SSM:GetParameter`` with an explicit
  ``region``. IAM is scoped to that one parameter ARN (v1 granted ``ssm:GetParameter``
  on ``*``).

**Staleness.** A custom resource only re-runs when its properties change. v1 used a
constant physical id and never re-read, so a replaced WebACL left CloudFront pointing
at a deleted ACL. Here ``fingerprint`` is folded into the physical id: the producer
changes it exactly when the value can change (see ``EdgeStackProps.fingerprint``),
which changes this resource's properties and forces a fresh read.
"""

from __future__ import annotations

from aws_cdk import Stack, Token
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from .._cdk import Construct
from ..compute.custom_resource_provider import (
    AwsCustomResourceWithLogGroup,
    AwsCustomResourceWithLogGroupProps,
)


class CrossRegionSsmValue(Construct):
    """The deploy-time value of an SSM String parameter in ``region``."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        parameter_name: str,
        region: str,
        fingerprint: str = "",
    ) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)
        self._cross_region = Token.is_unresolved(stack.region) or stack.region != region

        if not self._cross_region:
            self._value = ssm.StringParameter.value_for_string_parameter(self, parameter_name)
            return

        call = cr.AwsSdkCall(
            service="SSM",
            action="getParameter",
            parameters={"Name": parameter_name},
            region=region,
            physical_resource_id=cr.PhysicalResourceId.of(
                f"{parameter_name}@{region}#{fingerprint}"
            ),
        )
        self._reader = AwsCustomResourceWithLogGroup(
            self,
            "Read",
            props=AwsCustomResourceWithLogGroupProps(
                on_create=call,
                on_update=call,
                policy=cr.AwsCustomResourcePolicy.from_statements(
                    [
                        iam.PolicyStatement(
                            actions=["ssm:GetParameter"],
                            resources=[
                                stack.format_arn(
                                    service="ssm",
                                    region=region,
                                    resource="parameter",
                                    # parameter_name is absolute ("/a/b"); the ARN
                                    # form is parameter/a/b.
                                    resource_name=parameter_name.lstrip("/"),
                                )
                            ],
                        )
                    ]
                ),
            ),
        )
        self._value = self._reader.get_response_field("Parameter.Value")

    @property
    def value(self) -> str:
        """The parameter value (a deploy-time token)."""
        return self._value

    @property
    def is_cross_region(self) -> bool:
        return self._cross_region
