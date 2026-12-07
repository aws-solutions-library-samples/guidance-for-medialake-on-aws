"""One AWS SDK retry policy for every Lambda function in the app.

:class:`SdkRetryDefaults` is an Aspect that sets ``AWS_RETRY_MODE`` and
``AWS_MAX_ATTEMPTS`` on every ``AWS::Lambda::Function``, from
:meth:`constants.Lambda.sdk_retry_env` and the function's own timeout. Those are
the SDKs' standard environment settings, so every client a function creates
(boto3, JS v3, Java v2, Rust) retries throttling and transient errors with the
same exponential backoff and jitter, without each call site building a
``Config``.

Why an Aspect on the app root, not the Lambda factory: resource creation happens
in functions built several ways (``LambdaFactory``, plain ``lambda_.Function``,
CDK provider frameworks), and the failure this fixes was account-wide IAM
throttling under concurrent pipeline deploys, which any of them can hit. The
same reasoning put ``EventsV2PublishGrantMirror`` on the app root.

Functions created at RUN time by the provisioners (per-pipeline node and trigger
Lambdas) are not in the CDK app, so this does not reach them.
"""

from __future__ import annotations

from typing import Any

import jsii
from aws_cdk import CfnResource, IAspect, Token
from aws_cdk import aws_lambda as lambda_

from constants import Lambda

#: Timeout of CDK's singleton provider handlers (``CustomResourceProvider``,
#: ``LogRetention``), which this aspect cannot read off a plain ``CfnResource``.
_CDK_PROVIDER_TIMEOUT_SECONDS = 900


@jsii.implements(IAspect)
class SdkRetryDefaults:
    """Set the SDK retry environment on every Lambda function (module docstring)."""

    def visit(self, node: Any) -> None:  # noqa: D102 — IAspect
        if isinstance(node, lambda_.CfnFunction):
            timeout = node.timeout
            # An unresolvable timeout is treated as in-request: fewer attempts can
            # only make a call fail sooner, never outlive the function.
            if timeout is None:
                seconds = None
            elif Token.is_unresolved(timeout):
                seconds = Lambda.SDK_IN_REQUEST_TIMEOUT_SECONDS
            else:
                seconds = int(timeout)
        elif isinstance(node, CfnResource) and node.cfn_resource_type == "AWS::Lambda::Function":
            # CDK's own provider handlers (S3 auto-delete, log retention) are plain
            # CfnResources whose properties are not readable here. They all run with
            # a 900 s timeout, so they get the background budget.
            seconds = _CDK_PROVIDER_TIMEOUT_SECONDS
        else:
            return
        for key, value in Lambda.sdk_retry_env(seconds).items():
            node.add_property_override(f"Environment.Variables.{key}", value)
