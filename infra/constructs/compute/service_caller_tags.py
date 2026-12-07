"""Tag every Lambda execution role in the app as a platform service caller.

The custom authorizer accepts a caller proof for a platform service (any
``X-Source-Service`` without a binding of its own) only when the proven role carries
``MediaLakeServiceCaller=true`` (service-caller-proof design, section 9). This
Aspect sets that tag on the ``AWS::IAM::Role`` behind every ``AWS::Lambda::Function``
the app defines, so a function built any way (``LambdaFactory``, a plain
``lambda_.Function``, a CDK provider framework) is covered.

What stays untagged, on purpose: roles this app creates for code it does not own at
synth time (the AgentCore runtimes; they are not Lambda roles), and the roles the
provisioners create at run time for pipeline nodes and connectors, which are not in
the CDK app at all. A proof from one of those cannot act as a platform service. Only
the deploy sets this tag: no runtime role holds ``iam:TagRole`` on platform roles.
"""

from __future__ import annotations

from typing import Any

import jsii
from aws_cdk import IAspect
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_

#: The tag key the authorizer reads (``iam_strategy.SERVICE_CALLER_TAG``).
SERVICE_CALLER_TAG = "MediaLakeServiceCaller"


@jsii.implements(IAspect)
class ServiceCallerTags:
    """Tag the execution role of every Lambda function (module docstring)."""

    def visit(self, node: Any) -> None:  # noqa: D102 — IAspect
        if isinstance(node, lambda_.Function):
            role = node.role
            if isinstance(role, iam.Role):
                # On the CfnRole's own tag manager: ``Tags.of`` would add an aspect from
                # inside an aspect, which CDK refuses as a possible infinite loop.
                cfn = role.node.default_child
                if isinstance(cfn, iam.CfnRole):
                    cfn.tags.set_tag(SERVICE_CALLER_TAG, "true")
