"""AgentCore Web Search grant — the runtime constants and the node gate.

``web-search`` (the generic search node) and ``classify-entities-web`` (which
checks whether a name read from a lower third is a person or an organisation)
call Amazon Bedrock AgentCore Web Search (``bedrock-agentcore:InvokeWebSearch``).
``pipelines.infra.provisioner`` builds the inline grant on each per-pipeline role
from these names; the permissions-boundary CEILING over that grant is declared in
``infra/constants/_services/web_search_features.py``.

The duplication is forced, not chosen: a CDK synth runs without the Lambda
layers on its path, so a stack cannot import this module, and a Lambda cannot
import ``infra``. An infra test
(``infra/tests/stacks/test_pipelines_service_stack.py``) asserts the two copies
are identical, because an action or ARN missing from the ceiling silently caps
the grant and the resulting AccessDenied names neither file.

Two rules are load-bearing:

**Withhold on unknown.** ``None`` or an empty node set reads as "does not need
web search", as :func:`shared_utilities.identity_features.pipeline_needs_rekognition`
does. A caller that cannot name the pipeline's nodes has not established that
it needs the grant.

**An exact set, never a prefix.** Only the node types listed here get the grant.
A prefix such as ``classify-entities-`` would hand it to any future node of that
family without a review; adding a type to the set is that review.

"""

from __future__ import annotations

__all__ = [
    "WEB_SEARCH_ACTIONS",
    "WEB_SEARCH_NODE_TYPES",
    "WEB_SEARCH_TOOL_ID",
    "pipeline_needs_web_search",
    "web_search_tool_arn",
]

#: The AWS-managed AgentCore Web Search tool. No resource is created for it.
WEB_SEARCH_TOOL_ID = "web-search.v1"

#: The one action the node calls. No wildcard: the grant is exactly this call.
WEB_SEARCH_ACTIONS: tuple[str, ...] = ("bedrock-agentcore:InvokeWebSearch",)

#: Node types whose presence in a pipeline attaches the grant, matched exactly.
#: ``classify-entities-web`` ships with the lower-third pipeline work; listing it before
#: the node exists grants nothing, because no pipeline can contain it yet.
WEB_SEARCH_NODE_TYPES: frozenset[str] = frozenset({"web-search", "classify-entities-web"})


def web_search_tool_arn(region: str, partition: str = "aws") -> str:
    """ARN of the managed Web Search tool in ``region``.

    The account field is the literal ``aws`` because the tool is AWS-managed.
    The partition is an argument so a port to another partition changes one call.
    """
    return f"arn:{partition}:bedrock-agentcore:{region}:aws:tool/{WEB_SEARCH_TOOL_ID}"


def pipeline_needs_web_search(node_types: object) -> bool:
    """Whether a pipeline's node set requires the AgentCore Web Search grant.

    ``None`` / empty reads as **False** (withhold on unknown). Membership is
    exact on ``str(node_type)``; a look-alike name such as
    ``classify-entities-web-x`` does not qualify.
    """
    if not node_types:
        return False
    return any(str(node_type) in WEB_SEARCH_NODE_TYPES for node_type in node_types)  # type: ignore[attr-defined]
