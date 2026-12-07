"""Constants for the us-east-1 edge tier (CloudFront WAF, CloudFront certificate)
and the Cognito WAF.

"""

from __future__ import annotations

from constants._regions import Regions


class Edge:
    """Edge-tier naming and defaults."""

    #: Region every edge resource lives in (CLOUDFRONT-scope WAF, CloudFront ACM cert).
    REGION: str = Regions.EDGE

    #: Tag carried by edge resources recording the region of the environment they
    #: serve. An environment in eu-west-1 keeps its EdgeStack in us-east-1, next to
    #: any us-east-1 environment sharing the same resource prefix; the cleanup
    #: pipeline uses this tag to tell the two apart, so a teardown of one region
    #: never deletes another region's edge.
    HOME_REGION_TAG: str = "media_lake_home_region"

    #: Default per-source-IP limit for the CloudFront ACL (requests / 5 minutes).
    #: WAF aggregates on source IP and an office/VPN NAT presents every user behind
    #: one IP; the UI polls (execution monitoring, deployment status), so 2000 used to
    #: throttle legitimate multi-user sites. 10000 (~33 req/s) still stops volumetric
    #: abuse from a single source.
    CLOUDFRONT_RATE_LIMIT_PER_5MIN: int = 10000

    #: Default per-source-IP limit for the Cognito user-pool ACL. Covers sign-in,
    #: token refresh, hosted UI and password recovery. Legitimate traffic is a few
    #: requests per user per hour; this stops credential stuffing and SMS/email
    #: pumping from one source while leaving room for a large office NAT.
    COGNITO_RATE_LIMIT_PER_5MIN: int = 2000

    #: Default per-source-IP limit on the public password-reset routes
    #: (``/v1/password-reset/``) at the CloudFront ACL, the one layer that sees the
    #: real client IP. A person needs a handful of requests per reset; the limit
    #: stops reset-email pumping and code guessing from one source.
    PASSWORD_RESET_RATE_LIMIT_PER_5MIN: int = 20

    #: URI prefix of the public password-reset routes as CloudFront sees them
    #: (the API stage, ``v1``, is part of the path; see frontend_site.py).
    PASSWORD_RESET_PATH_PREFIX: str = "/v1/password-reset/"

    #: WAF minimum and maximum for a rate-based rule limit.
    RATE_LIMIT_MIN: int = 10
    RATE_LIMIT_MAX: int = 2_000_000_000

    #: WAF log-group names MUST start with this prefix.
    WAF_LOG_GROUP_PREFIX: str = "aws-waf-logs-"
    DEFAULT_WAF_LOG_RETENTION_DAYS: int = 30

    @staticmethod
    def stack_name(resource_prefix: str, environment: str) -> str:
        return f"{resource_prefix}-{environment}-EdgeStack"

    @staticmethod
    def cloudfront_waf_acl_name(resource_prefix: str, environment: str) -> str:
        """Explicit ACL name — {prefix}-{env}- so the cleanup pipeline can find it.

        CloudFormation-generated names (``UIDeploymentDistributionDefaultWebACL-xxxx``)
        carried no prefix, so the name-matching sweep never saw them.
        """
        return f"{resource_prefix}-{environment}-cloudfront-waf"

    @staticmethod
    def cloudfront_waf_log_group_name(resource_prefix: str, environment: str) -> str:
        return f"{Edge.WAF_LOG_GROUP_PREFIX}{resource_prefix}-{environment}-cloudfront"

    @staticmethod
    def cognito_waf_acl_name(resource_prefix: str, environment: str) -> str:
        return f"{resource_prefix}-{environment}-cognito-waf"

    @staticmethod
    def cognito_waf_log_group_name(resource_prefix: str, environment: str) -> str:
        return f"{Edge.WAF_LOG_GROUP_PREFIX}{resource_prefix}-{environment}-cognito"

    class SSMPaths:
        """Parameters EdgeStack writes IN us-east-1 (never in the environment region)."""

        @staticmethod
        def cloudfront_waf_acl_arn(resource_prefix: str, environment: str) -> str:
            return f"/{resource_prefix}/{environment}/edge/cloudfront-waf-acl-arn"

        @staticmethod
        def cloudfront_certificate_arn(resource_prefix: str, environment: str) -> str:
            return f"/{resource_prefix}/{environment}/edge/cloudfront-certificate-arn"
