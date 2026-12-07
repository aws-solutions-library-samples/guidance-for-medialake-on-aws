# Layer Consumer Example

This example demonstrates how to use Lambda layers built by the CodeBuild system.

## CDK Usage

```python
from aws_cdk import aws_lambda as lambda_
from cdk_constructs import (
    BaseLambdaConstruct,
    BaseLambdaProps,
    LayerLookupConstruct,
    AuthorizerDepsLayerConstruct,
)

# Option 1: Use LayerLookupConstruct for generic layer lookup
shared_layer = LayerLookupConstruct.from_ssm(
    self,
    "SharedUtils",
    layer_name="shared-utilities",
    python_version="3.13",
    architecture="arm64",
    environment="dev",
)

# Option 2: Use construct-specific lookup methods
auth_deps_layer = AuthorizerDepsLayerConstruct.from_ssm_lookup(
    self,
    "AuthDeps",
    environment="dev",
    python_version="3.13",
    architecture="arm64",
)

# Create Lambda function with layers
example_lambda = BaseLambdaConstruct(
    self,
    "LayerConsumer",
    props=BaseLambdaProps(
        function_name="layer-consumer-example",
        entry="lambdas/examples/layer-consumer",
        environment="dev",
        additional_layers=[shared_layer, auth_deps_layer],
    ),
)
```

## Layer Dependencies

This example uses two layers:

### shared-utilities (CodeBuild)

- `shared_utilities.jwt_claims`: JWTClaims dataclass
- `shared_utilities.origin_verify`: X-Origin-Verify validation
- `shared_utilities.auth_utils`: Tenant isolation, RBAC, self-access checks
- `shared_utilities.middleware`: API and background middleware
- Plus: pagination, ID generation, DynamoDB helpers, etc.

### authorizer-deps (Native Dependencies)

- `pydantic`: Data validation
- `pyjwt[crypto]`: JWT token verification
- `cryptography`: Cryptographic operations
- `requests`: HTTP client
- `cachetools`: Caching utilities

## Testing Locally

```bash
# Install layer dependencies locally for testing
pip install pydantic pyjwt[crypto] cryptography requests cachetools

# Run the Lambda locally (requires SAM CLI)
sam local invoke LayerConsumer -e events/example.json
```

## Deployment

1. Deploy the LayerBuildStack first:

   ```bash
   npx cdk deploy <prefix>-dev-LayerBuildStack
   ```

2. Trigger layer builds:

   ```bash
   ./infrastructure/lambdas/layers/scripts/build-all.sh dev --wait
   ```

3. Deploy your stack with the Lambda function:
   ```bash
   npx cdk deploy MyStack
   ```

## Verifying Layer Attachment

After deployment, verify layers are attached:

```bash
aws lambda get-function --function-name layer-consumer-example \
    --query 'Configuration.Layers[*].Arn'
```

Expected output:

```json
[
  "arn:aws:lambda:us-east-1:123456789012:layer:ml-shared-utilities-py313-arm64-dev:1",
  "arn:aws:lambda:us-east-1:123456789012:layer:ml-authorizer-deps-py313-arm64-dev:1"
]
```
