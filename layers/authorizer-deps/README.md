# Authorizer Dependencies Layer

Lambda layer containing dependencies for the custom authorizer Lambda function.

## Dependencies

- `pydantic>=2.5.0` - Data validation
- `pyjwt[crypto]>=2.8.0` - JWT token verification
- `cryptography>=41.0.0` - Cryptographic operations
- `requests>=2.31.0` - HTTP client
- `cachetools>=5.3.0` - Caching utilities

## Build Process

This layer is built using CodeBuild to ensure binary compatibility with Lambda runtimes.

### Prerequisites

1. Deploy the `{prefix}-{env}-LayerBuildStack`:

   ```bash
   cdk deploy <prefix>-dev-LayerBuildStack
   ```

2. This creates CodeBuild projects for each Python version and architecture combination:
   - `ml-authorizer-deps-py313-arm64-dev`
   - `ml-authorizer-deps-py313-x86_64-dev`

### Building the Layer

Use the helper script to build and publish the layer:

```bash
# Build for Python 3.13 ARM64 (default, recommended)
./scripts/build-authorizer-layer.sh dev

# Build for specific configuration
./scripts/build-authorizer-layer.sh dev 3.13 arm64
./scripts/build-authorizer-layer.sh prod 3.12 x86_64
```

Or trigger CodeBuild directly:

```bash
# Start build
aws codebuild start-build --project-name ml-authorizer-deps-py313-arm64-dev

# Check status
aws codebuild batch-get-builds --ids <build-id> --query 'builds[0].buildStatus'
```

### Layer ARN Storage

After a successful build, the layer ARN is stored in SSM Parameter Store:

```
/{prefix}/{environment}/layers/authorizer-deps/python{version}/{architecture}/arn
```

(`{prefix}` is the configured `resource_prefix`, e.g. `ml2`.) Example paths:

- `/ml2/dev/layers/authorizer-deps/python3.13/arm64/arn`
- `/ml2/prod/layers/authorizer-deps/python3.13/x86_64/arn`

### Using the Layer in CDK

The layer is referenced via SSM lookup in CDK stacks:

```python
from cdk_constructs.authorizer_deps_layer import AuthorizerDepsLayerConstruct

# Look up the layer ARN from SSM
layer = AuthorizerDepsLayerConstruct.from_ssm_lookup(
    self,
    "AuthorizerDepsLayer",
    environment="dev",
    python_version="3.13",
    architecture="arm64",
)

# Use in Lambda
lambda_function = BaseLambdaConstruct(
    self,
    "MyLambda",
    props=BaseLambdaProps(
        function_name="my-function",
        entry="lambdas/my-function",
        environment="dev",
        additional_layers=[layer],
    ),
)
```

## Deployment Order

1. Deploy `{prefix}-{env}-LayerBuildStack` (creates CodeBuild projects)
2. Run `./scripts/build-authorizer-layer.sh` (builds and publishes layer)
3. Deploy `{prefix}-{env}-ApiStack` (references layer via SSM)

## Supported Configurations

| Python Version | Architecture | Runtime    |
| -------------- | ------------ | ---------- |
| 3.13           | arm64        | python3.13 |
| 3.13           | x86_64       | python3.13 |

## Layer Structure

The layer is packaged with the following structure:

```
python/
└── lib/
    └── python3.x/
        └── site-packages/
            ├── pydantic/
            ├── jwt/
            ├── cryptography/
            ├── requests/
            ├── cachetools/
            └── ... (dependencies)
```

This structure ensures packages are automatically available in Lambda's Python path.
