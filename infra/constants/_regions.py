"""Region capability table — the one place that says where Media Lake can run.

Three lists used to answer this independently and disagreed: the deploy-config
schema's ``VALID_AWS_REGIONS``, ``scripts/deploy-configure.py``'s menu ("us-east-1
is currently the only supported region") and Search's Bedrock KB region list. They
now all read from here.
"""

from __future__ import annotations


class Regions:
    """Deployment-region facts."""

    #: CloudFront is a global service whose control-plane resources live in
    #: us-east-1: a CLOUDFRONT-scope WAF WebACL and the ACM certificate attached to a
    #: distribution can ONLY be created there, whatever region the rest of the
    #: environment deploys to. ``EdgeStack`` is pinned to this region.
    EDGE: str = "us-east-1"

    #: Regions ``deploy-config.yaml`` accepts for ``aws_region``.
    DEPLOYABLE: tuple[str, ...] = (
        "us-east-1",
        "us-east-2",
        "us-west-1",
        "us-west-2",
        "eu-west-1",
        "eu-west-2",
        "eu-west-3",
        "eu-central-1",
        "eu-north-1",
        "ap-southeast-1",
        "ap-southeast-2",
        "ap-northeast-1",
        "ap-northeast-2",
        "ap-northeast-3",
        "ap-south-1",
        "ca-central-1",
        "sa-east-1",
    )

    #: Regions ``deploy-configure.py`` offers; others in DEPLOYABLE still pass
    #: validation but are the operator's call. us-east-1 is the long-standing
    #: deployment region. eu-west-1 (2026-09-29): 30 of 38 stacks, the us-east-1
    #: EdgeStack, the cross-region WAF read and the cleanup teardown were verified
    #: live; the rest stopped on the account's 1,000 IAM-role quota (one environment
    #: uses ~520 roles), not on a region problem.
    VALIDATED: tuple[str, ...] = ("us-east-1", "eu-west-1")

    #: Optional features whose AWS dependencies exist only in some regions. The stack
    #: still deploys elsewhere; the feature is inert/refused at runtime, and synth
    #: prints a warning so the operator knows before the first request fails.
    FEATURES: dict[str, tuple[str, ...]] = {
        # Managed Bedrock KB + TwelveLabs Marengo Embed 3.0 in-Region (async invoke
        # is in-Region only). See SearchService.BedrockKnowledgeBase.
        "search.bedrock_knowledge_base": ("us-east-1", "eu-west-1"),
        # TwelveLabs Marengo Embed 3.0 in-Region (generate-embeddings and search
        # query embedding), from
        # https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-twelvelabs-marengo-embed-3-0.html
        # (accessed 2026-12-01). Mirrors BedrockModels.IN_REGION.
        "bedrock.marengo_embed_3": ("us-east-1", "eu-west-1", "ap-northeast-2"),
        # Amazon Titan Text Embeddings v2 in-Region (entity semantic search): every
        # deployable Region except us-west-1 and ap-southeast-1, from
        # https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-titan-text-embeddings-v2.html
        # (accessed 2026-12-01).
        "entities.semantic_search": (
            "us-east-1",
            "us-east-2",
            "us-west-2",
            "ca-central-1",
            "eu-central-1",
            "eu-north-1",
            "eu-west-1",
            "eu-west-2",
            "eu-west-3",
            "ap-northeast-1",
            "ap-northeast-2",
            "ap-northeast-3",
            "ap-south-1",
            "ap-southeast-2",
            "sa-east-1",
        ),
        # EventBridge Custom Event Bus (EventsV2), from the EventBridge feature
        # availability table (verified 2026-11-11). Where it is absent the platform
        # stays on the classic bus: producers publish classic and no V2 subscriber,
        # bridge or endpoint is created. See constants._events.EventsV2.
        "events.v2": (
            "us-east-1",
            "us-east-2",
            "us-west-2",
            "ap-east-1",
            "ap-northeast-1",
            "ap-south-1",
            "ap-southeast-1",
            "ap-southeast-2",
            "ap-southeast-5",
            "ap-southeast-7",
            "eu-central-1",
            "eu-north-1",
            "eu-south-2",
            "eu-west-1",
        ),
    }

    #: Regions where CodeBuild offers AWS Lambda compute (``BUILD_LAMBDA_*``). The
    #: layer, domain-layer and connector package builds use it where it exists —
    #: faster start-up, and the images are the Lambda runtime's own. Elsewhere
    #: CodeBuild rejects the project at create time ("LambdaCompute feature is not
    #: supported in region"), so those builds fall back to an EC2 standard image
    #: pinned to the same Python. Source:
    #: https://docs.aws.amazon.com/codebuild/latest/userguide/lambda.html
    CODEBUILD_LAMBDA_COMPUTE: tuple[str, ...] = (
        "us-east-1",
        "us-east-2",
        "us-west-2",
        "ap-south-1",
        "ap-southeast-1",
        "ap-southeast-2",
        "ap-northeast-1",
        "eu-central-1",
        "eu-west-1",
        "sa-east-1",
    )

    @classmethod
    def unavailable_features(cls, region: str) -> list[str]:
        """Feature keys from :attr:`FEATURES` that are not offered in ``region``."""
        return sorted(k for k, regions in cls.FEATURES.items() if region not in regions)
