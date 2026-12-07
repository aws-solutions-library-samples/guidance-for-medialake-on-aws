"""sync_to_agentcore worker Lambda entry point.

Triggered by EventBridge on ``AgentCreated`` / ``AgentUpdated`` / ``AgentDeleted``.
Provisions, updates, or removes the agent definition in AgentCore Runtime and
configures its memory strategies.

"""

from aws_lambda_powertools import Logger, Metrics, Tracer

from shared_utilities import background_middleware

# Dual-context import. Lambda loads handler.py as a TOP-LEVEL module
# (handler="handler.handler"), where a relative import raises
# ImportModuleError; the test suite imports this same file as part of the
# ``agents.workers`` PACKAGE, where a bare absolute import is not
# resolvable. This worker crash-looped on every stream record in a deployed
# environment while its tests passed, because those two contexts disagree.
try:  # pragma: no cover - the Lambda flat-module context
    from logic import sync_agent_to_agentcore
except ImportError:  # pragma: no cover - exercised in the package context by tests
    from .logic import sync_agent_to_agentcore  # type: ignore[no-redef]

logger = Logger()
tracer = Tracer()
metrics = Metrics()


@background_middleware(logger, tracer, metrics)
def handler(event, _context):
    """Handle an agent lifecycle EventBridge event."""
    return sync_agent_to_agentcore(event)
