"""Example Lambda function demonstrating layer usage.

This Lambda function shows how to use layers built by the CodeBuild system.
It imports modules from the shared-utilities layer and the
authorizer-deps layer (native dependencies).

"""

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.logging import correlation_paths

# Initialize Powertools
logger = Logger()
tracer = Tracer()
app = APIGatewayRestResolver()


@app.get("/example")
@tracer.capture_method
def get_example():
    """Example endpoint demonstrating layer imports.

    This endpoint imports and uses modules from Lambda layers:
    - shared_utilities: From the shared-utilities layer (JWT claims, origin verify, etc.)
    - pydantic: From the authorizer-deps layer (native dependencies)
    """
    # Import from shared-utilities layer
    try:
        from shared_utilities.jwt_claims import JWTClaims  # noqa: F401

        jwt_available = True
        jwt_version = "available (shared_utilities.jwt_claims)"
    except ImportError as e:
        jwt_available = False
        jwt_version = str(e)

    # Import from authorizer-deps layer (native dependencies)
    try:
        import pydantic

        pydantic_available = True
        pydantic_version = pydantic.__version__
    except ImportError as e:
        pydantic_available = False
        pydantic_version = str(e)

    try:
        import jwt

        pyjwt_available = True
        pyjwt_version = jwt.__version__
    except ImportError as e:
        pyjwt_available = False
        pyjwt_version = str(e)

    try:
        import cryptography

        crypto_available = True
        crypto_version = cryptography.__version__
    except ImportError as e:
        crypto_available = False
        crypto_version = str(e)

    try:
        import requests

        requests_available = True
        requests_version = requests.__version__
    except ImportError as e:
        requests_available = False
        requests_version = str(e)

    try:
        import cachetools

        cachetools_available = True
        cachetools_version = cachetools.__version__
    except ImportError as e:
        cachetools_available = False
        cachetools_version = str(e)

    return {
        "message": "Layer consumer example",
        "layers": {
            "shared_utilities_jwt": {
                "available": jwt_available,
                "version": jwt_version,
            },
            "pydantic": {
                "available": pydantic_available,
                "version": pydantic_version,
            },
            "pyjwt": {
                "available": pyjwt_available,
                "version": pyjwt_version,
            },
            "cryptography": {
                "available": crypto_available,
                "version": crypto_version,
            },
            "requests": {
                "available": requests_available,
                "version": requests_version,
            },
            "cachetools": {
                "available": cachetools_available,
                "version": cachetools_version,
            },
        },
    }


@logger.inject_lambda_context(correlation_id_path=correlation_paths.API_GATEWAY_REST)
@tracer.capture_lambda_handler
def handler(event, context):
    """Lambda handler."""
    return app.resolve(event, context)
