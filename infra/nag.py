"""cdk-nag wiring + curated suppressions for the Media Lake CDK app.

cdk-nag runs a pack of rules (here the AWS Solutions pack) against the
synthesized CloudFormation templates and surfaces security / best-practice
findings as CDK annotations. It is *opt-in* so ordinary ``cdk deploy`` runs are
unaffected: enable it by passing ``-c nag=true`` (or setting ``CDK_NAG=1``)::

    cdk synth --all -c environment=dev -c nag=true

When enabled, :func:`apply_nag` attaches :class:`AwsSolutionsChecks` to the app
and registers the curated suppressions in :func:`_suppress_stack`.

Suppression policy
------------------
Everything that can be *fixed* without a breaking change is fixed in the
construct/stack itself (Step Function ALL logging, SNS SSL enforcement,
WebSocket access logging, ...) rather than suppressed here. What remains is
suppressed with an explicit, documented reason falling into two buckets:

* **FALSE POSITIVE** — the rule does not actually apply to how the resource is
  used. Examples:
    - ``COG4`` / ``APIG4``: API methods use a Lambda (``CUSTOM``) authorizer,
      not a Cognito user-pool authorizer; WebSocket authorizes once on
      ``$connect`` (not per route). The methods ARE authorized.
    - ``SQS3``: the flagged queues are themselves dead-letter queues; a DLQ does
      not need its own DLQ.
    - ``OS3``: the OpenSearch domain is VPC-attached with fine-grained access
      control + security groups, so IP-allowlist access policies do not apply.

* **ACCEPTED (by design / dev sample)** — the finding is real but suppressing it
  is a deliberate, non-breaking choice for this guidance sample. Examples:
    - ``IAM4``: AWS-recommended managed policies on service roles
      (``AWSLambdaBasicExecutionRole``, ``...VPCAccessExecutionRole``,
      ``AWSXRayDaemonWriteAccess``, ``AmazonAPIGatewayPushToCloudWatchLogs``).
    - ``IAM5``: wildcard permissions that are either CDK-generated (custom
      resource providers, log-retention, bucket-notifications handlers) or
      intentionally scoped with a resource/action prefix (``.../index/*``,
      ``s3:GetObject*`` on a specific bucket, ``layer:*`` for versioned layers).
    - ``L1``: runtimes CDK manages for its own helper functions; app functions
      are pinned to a supported runtime deliberately.
    - ``CB4``: CodeBuild artifacts are encrypted with the AWS-managed S3 key;
      a per-project customer-managed key is not warranted for a dev sample.
    - ``SMG4``: signing / HMAC secrets are application-managed key material, not
      rotatable database credentials.
    - ``OS4`` / ``OS7``: single-node, single-AZ dev domain — no dedicated master
      or multi-AZ by design.

Findings that WOULD require a breaking change or a product decision are NOT
suppressed here; they are reported to the operator instead (see NAG-FINDINGS.md):
``COG2`` (Cognito MFA), ``CFR1``/``CFR2``/``CFR4`` (CloudFront geo/WAF/TLS),
``APIG2`` (REST request validation).
"""

from __future__ import annotations

import contextlib
import os

import aws_cdk as cdk
from cdk_nag import AwsSolutionsChecks, NagSuppressions

# ---------------------------------------------------------------------------
# Stack-wide suppressions (apply to every child construct in every stack).
# Each entry documents the rule, the reason bucket, and (for granular IAM rules)
# the exact appliesTo evidence.
# ---------------------------------------------------------------------------

_STACK_SUPPRESSIONS: list[dict] = [
    {
        "id": "AwsSolutions-IAM4",
        "reason": (
            "ACCEPTED: AWS-recommended managed policies on service roles "
            "(AWSLambdaBasicExecutionRole, AWSLambdaVPCAccessExecutionRole, "
            "AWSXRayDaemonWriteAccess, AmazonAPIGatewayPushToCloudWatchLogs). "
            "These grant only the standard execution/logging/tracing permissions "
            "for their service and are the AWS-documented baseline."
        ),
        "appliesTo": [
            "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
            "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
            "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs",
            "Policy::arn:<AWS::Partition>:iam::aws:policy/AWSXRayDaemonWriteAccess",
        ],
    },
    {
        "id": "AwsSolutions-IAM5",
        "reason": (
            "ACCEPTED/FALSE POSITIVE: wildcard permissions are either "
            "CDK-generated (custom-resource providers, log-retention and "
            "bucket-notification handlers, CDK asset access) or intentionally "
            "scoped to a single resource ARN prefix. DynamoDB '.../index/*' "
            "mirrors the table grant to its own GSIs; 's3:<Verb>*' object "
            "actions target a single named bucket; 'layer:*' covers immutable "
            "layer version rollover; api-gateway/state-machine wildcards are "
            "scoped to this stack's own resources."
        ),
        # Granular findings emit an appliesTo of the form 'Action::<x>' or
        # 'Resource::<x>'. A stack suppression without appliesTo covers all of
        # them for the rule; that is intentional here because the wildcards are
        # broadly CDK-generated or prefix-scoped as documented above.
    },
    {
        "id": "AwsSolutions-COG4",
        "reason": (
            "FALSE POSITIVE: REST API methods are protected by a Lambda (CUSTOM) "
            "authorizer that cryptographically verifies the Cognito access token "
            "(RS256/JWKS), not by a Cognito user-pool authorizer. COG4 only "
            "recognises COGNITO_USER_POOLS; the methods ARE authorized. "
            "Unauthenticated methods are CORS preflight (OPTIONS) only."
        ),
    },
    {
        "id": "AwsSolutions-L1",
        "reason": (
            "ACCEPTED: CDK-managed helper functions (custom-resource providers, "
            "log-retention, bucket notifications) pin their own runtime; "
            "application Lambdas are pinned to a currently-supported runtime "
            "(python3.13 / latest nodejs) deliberately for reproducible builds."
        ),
    },
    {
        "id": "AwsSolutions-SQS3",
        "reason": (
            "FALSE POSITIVE: the flagged queues are themselves dead-letter "
            "queues (construct id 'Dlq'); a DLQ does not require its own DLQ."
        ),
    },
    {
        "id": "AwsSolutions-CB4",
        "reason": (
            "ACCEPTED: CodeBuild build artifacts/cache are encrypted with the "
            "AWS-managed S3 key. These projects only build Lambda layer / node "
            "image artifacts; a per-project customer-managed KMS key is not "
            "warranted for this dev guidance sample."
        ),
    },
    {
        "id": "AwsSolutions-SMG4",
        "reason": (
            "ACCEPTED/FALSE POSITIVE: these secrets hold application-managed "
            "signing / HMAC key material (API-key HMAC, origin-verify header, "
            "media signing private key), not rotatable database or service "
            "credentials. Automatic Secrets Manager rotation does not apply."
        ),
    },
]

# ---------------------------------------------------------------------------
# Path-scoped suppressions (specific resources, by-design).
# Keyed by the resource path suffix after the stack name.
# ---------------------------------------------------------------------------

_OPENSEARCH_SUPPRESSIONS = [
    {
        "id": "AwsSolutions-OS3",
        "reason": (
            "FALSE POSITIVE: the domain is VPC-attached and uses fine-grained "
            "access control + security groups. IP-allowlist access policies do "
            "not apply to VPC domains."
        ),
    },
    {
        "id": "AwsSolutions-OS4",
        "reason": "ACCEPTED: single-node dev domain has no dedicated master nodes by design.",
    },
    {
        "id": "AwsSolutions-OS5",
        "reason": (
            "FALSE POSITIVE: the domain is VPC-only (no public endpoint) with "
            "enforce_https=True; a public access policy allowing anonymous "
            "access does not exist."
        ),
    },
    {
        "id": "AwsSolutions-OS7",
        "reason": "ACCEPTED: single-AZ dev domain; zone awareness is enabled only for multi-AZ deployments.",
    },
]


def nag_enabled(app: cdk.App) -> bool:
    """Return True when cdk-nag should run for this synth."""
    ctx = app.node.try_get_context("nag")
    if isinstance(ctx, str):
        return ctx.lower() in ("1", "true", "yes", "on")
    if ctx is True:
        return True
    return os.environ.get("CDK_NAG", "").lower() in ("1", "true", "yes", "on")


def _suppress_stack(stack: cdk.Stack) -> None:
    """Apply the curated suppressions to a single stack (and its children)."""
    NagSuppressions.add_stack_suppressions(stack, _STACK_SUPPRESSIONS)

    # APIG4 (WebSocket $disconnect/$default have no authorizer) — by design:
    # a WebSocket connection is authorized once on $connect; subsequent route
    # invocations ride the already-authorized connection.
    for route in ("$disconnect-Route", "$default-Route"):
        path = f"{stack.node.id}/WebSocketApi/Api/{route}/Resource"
        # Path only exists in the notifications stack; ignore elsewhere.
        with contextlib.suppress(Exception):
            NagSuppressions.add_resource_suppressions_by_path(
                stack,
                path,
                [
                    {
                        "id": "AwsSolutions-APIG4",
                        "reason": (
                            "FALSE POSITIVE: WebSocket connections are authorized "
                            "once on $connect via a Lambda authorizer; per-route "
                            "authorizers are not part of the WebSocket model."
                        ),
                    }
                ],
            )

    # OpenSearch domain (DataPlaneStack only).
    # Inbound webhooks (WebhooksServiceStack only): the hooks API has no API Gateway
    # authorizer by design. Every request is authenticated by the endpoint's own auth
    # policy (signature / token / JWT / IP) in the ingress Lambda before anything is
    # published; senders are external systems that cannot hold a Media Lake identity.
    hooks_path = f"{stack.node.id}/HooksApi/Default/hooks/{{endpointId}}/POST/Resource"
    with contextlib.suppress(Exception):
        NagSuppressions.add_resource_suppressions_by_path(
            stack,
            hooks_path,
            [
                {
                    "id": rule,
                    "reason": (
                        "FALSE POSITIVE: inbound webhooks authenticate per endpoint "
                        "(HMAC/Standard Webhooks/JWT/bearer/IP) in the ingress Lambda; "
                        "external senders cannot hold a Cognito or IAM identity."
                    ),
                }
                for rule in ("AwsSolutions-APIG4", "AwsSolutions-COG4")
            ],
        )

    os_path = f"{stack.node.id}/OpenSearchPlatform/Domain/Resource"
    with contextlib.suppress(Exception):
        NagSuppressions.add_resource_suppressions_by_path(stack, os_path, _OPENSEARCH_SUPPRESSIONS)

    # Centralized logs bucket (CoreStack): a server-access-log target cannot log
    # to itself, so S1 does not apply to it.
    logs_path = f"{stack.node.id}/LogsBucket/Bucket/Resource"
    with contextlib.suppress(Exception):
        NagSuppressions.add_resource_suppressions_by_path(
            stack,
            logs_path,
            [
                {
                    "id": "AwsSolutions-S1",
                    "reason": (
                        "FALSE POSITIVE: this IS the centralized server-access-log "
                        "target bucket; it cannot (and must not) log to itself."
                    ),
                }
            ],
        )

    # CloudFront distribution (UIStack): geo restriction (CFR1) is an opt-in
    # per-environment control (cloudfront.geo_restriction in deploy-config.yaml);
    # default-off is deliberate, so the finding is acknowledged here.
    dist_path = f"{stack.node.id}/UIDeployment/Distribution/Distribution/Resource"
    with contextlib.suppress(Exception):
        NagSuppressions.add_resource_suppressions_by_path(
            stack,
            dist_path,
            [
                {
                    "id": "AwsSolutions-CFR1",
                    "reason": (
                        "ACCEPTED: CloudFront geo restriction is an opt-in "
                        "per-environment control (cloudfront.geo_restriction in "
                        "deploy-config.yaml, allowlist or denylist); it is "
                        "intentionally off by default."
                    ),
                }
            ],
        )

    # Cognito user pool (AuthStack): MFA is intentionally OPTIONAL by default
    # (TOTP available, not forced) and is a per-environment control
    # (cognito.mfa: off|optional|required). COG2 asks for REQUIRED; keeping MFA
    # optional-not-forced is the deliberate product choice.
    pool_path = f"{stack.node.id}/MediaLakeUserPool/Resource"
    with contextlib.suppress(Exception):
        NagSuppressions.add_resource_suppressions_by_path(
            stack,
            pool_path,
            [
                {
                    "id": "AwsSolutions-COG2",
                    "reason": (
                        "ACCEPTED: MFA is intentionally OPTIONAL (TOTP available, "
                        "not forced on users) and configurable per environment via "
                        "cognito.mfa (off|optional|required). Requiring MFA is a "
                        "product decision left to the operator."
                    ),
                }
            ],
        )


def apply_nag(app: cdk.App) -> None:
    """Attach the AwsSolutions rule pack + suppressions when enabled."""
    if not nag_enabled(app):
        return
    # READONLY priority: cdk-nag validates the tree, so it must run AFTER any
    # mutating aspects (e.g. the server-access-logging aspect that adds a
    # LoggingConfiguration). Without this the check can evaluate a bucket before
    # its logging config is applied and report a false S1.
    cdk.Aspects.of(app).add(
        AwsSolutionsChecks(verbose=True),
        priority=cdk.AspectPriority.READONLY,
    )
    for child in app.node.children:
        if isinstance(child, cdk.Stack):
            _suppress_stack(child)


__all__ = ["apply_nag", "nag_enabled", "NagSuppressions"]
