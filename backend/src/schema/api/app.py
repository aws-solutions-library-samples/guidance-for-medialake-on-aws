"""Shared app and tracer instances for the Schema API.

Separated from handler.py to avoid circular imports when route
modules need to reference ``app`` and ``tracer``.
"""

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver

from shared_utilities import register_exception_handlers

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)
