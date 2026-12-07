"""AgentCore Web Search constants — the permissions-boundary ceiling.

``web-search`` and ``classify-entities-web`` call Amazon Bedrock AgentCore Web Search. The
per-pipeline role receives the inline grant from the pipeline provisioner at
runtime; the pipelines service stack declares the permissions-boundary ceiling
over that grant from this class.

"""

from __future__ import annotations


class WebSearchFeatures:
    """Action and tool ARN for the AgentCore Web Search boundary statement."""

    # Mirrored in ``shared_utilities.web_search_features`` for the runtime side
    # (``pipelines.infra.provisioner`` builds the inline grant on each
    # per-pipeline role). The duplication is forced, not chosen: a CDK synth runs
    # without the Lambda layers on its path, so this stack cannot import the
    # layer, and a Lambda cannot import ``infra``. A parity test
    # (``infra/tests/stacks/test_pipelines_service_stack.py``) asserts the two
    # copies are identical, which matters because the boundary here is a CEILING
    # over the runtime grant: an action or ARN missing from this side silently
    # caps the grant, and the resulting ``AccessDenied`` names neither file.

    #: The AWS-managed AgentCore Web Search tool. No resource is created for it.
    WEB_SEARCH_TOOL_ID = "web-search.v1"

    #: The one action the node calls. No wildcard.
    WEB_SEARCH_ACTIONS: tuple[str, ...] = ("bedrock-agentcore:InvokeWebSearch",)

    @staticmethod
    def tool_arn(region: str, partition: str = "aws") -> str:
        """ARN of the managed Web Search tool; the account field is the literal ``aws``."""
        return (
            f"arn:{partition}:bedrock-agentcore:{region}:aws:tool/"
            f"{WebSearchFeatures.WEB_SEARCH_TOOL_ID}"
        )
