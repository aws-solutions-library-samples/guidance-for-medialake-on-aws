"""index_agents worker Lambda entry point.

Triggered by the DynamoDB Stream on the agents table. Projects ``META`` records
into the ``agents`` OpenSearch index (INSERT/MODIFY upsert, REMOVE delete).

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
    from logic import index_agent_records
except ImportError:  # pragma: no cover - exercised in the package context by tests
    from .logic import index_agent_records  # type: ignore[no-redef]

logger = Logger()
tracer = Tracer()
metrics = Metrics()


@background_middleware(logger, tracer, metrics)
def handler(event, _context):
    """Handle a DynamoDB Stream batch."""
    return index_agent_records(event)
