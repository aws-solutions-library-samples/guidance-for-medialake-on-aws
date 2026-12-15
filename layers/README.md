# Lambda Layer Build System

This directory contains the Lambda Layer build system for Media Lake. Layers are built using CodeBuild with Lambda compute images to ensure binary compatibility with Lambda's execution environment.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                    LayerBuildStack                               │
├─────────────────────────────────────────────────────────────────┤
│  ┌──────────────────────────────┐  ┌─────────────────────────┐  │
│  │ SharedUtilitiesLayer         │  │ AuthorizerDepsLayer      │  │
│  │ (CodeBuild)                  │  │ (CodeBuild)              │  │
│  │                              │  │                          │  │
│  │ ┌──────────────────────────┐ │  │ ┌──────────────────────┐ │  │
│  │ │ LayerBuildMatrixConstruct│ │  │ │ LayerBuildMatrix     │ │  │
│  │ │ py3.12-x86_64  arm64    │ │  │ │ py3.12-x86_64  arm64 │ │  │
│  │ │ py3.13-x86_64  arm64    │ │  │ │ py3.13-x86_64  arm64 │ │  │
│  │ └──────────────────────────┘ │  │ └──────────────────────┘ │  │
│  └──────────────────────────────┘  └─────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌─────────────────────────────────────────────────────────────────┐
│                    SSM Parameter Store                           │
│  /{prefix}/{env}/layers/{layer}/python{ver}/{arch}/arn          │
└─────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌─────────────────────────────────────────────────────────────────┐
│                    Consumer Stacks                               │
│  LayerLookupConstruct.from_ssm() → Lambda Functions             │
└─────────────────────────────────────────────────────────────────┘
```

## Layer Types

### Pure Python Layers (No CodeBuild)

Layers without native dependencies are bundled into the shared-utilities layer:

- **shared-utilities**: Common middleware, JWT claims parsing, origin verification, and helpers

### CodeBuild Layers (Native Dependencies)

Layers with native dependencies require CodeBuild for binary compatibility:

- **authorizer-deps**: pydantic, pyjwt[crypto], cryptography, requests, cachetools

## Directory Structure

```
layers/
├── README.md                    # This file
├── buildspecs/
│   └── build-layer.yml          # Shared buildspec for all layers
├── scripts/
│   ├── trigger-build.sh         # Trigger single layer build
│   └── build-all.sh             # Build all layers
├── authorizer-deps/             # Layer with native dependencies
│   └── pyproject.toml
└── shared-utilities/            # Shared utilities layer
    └── pyproject.toml
```

## Deployment Workflow

> **CI/CD Pipeline Ordering:** Domain layer builds MUST complete before `cdk synth` / `cdk deploy`.
> CDK synthesis resolves layer ARNs from SSM Parameter Store. If a layer hasn't been built,
> the SSM parameter won't exist and `cdk synth` will fail with an SSM resolution error.
> Required ordering: **layer build → CDK synth → CDK deploy**. If a layer build fails,
> halt deployment. Any CI pipeline you build must enforce this ordering.

### 1. Deploy the LayerBuildStack

```bash
npx cdk deploy <prefix>-dev-LayerBuildStack
```

This creates:

- CodeBuild projects for each layer × Python version × architecture
- (the `layers/` prefix of the shared `artifacts` bucket, created by CoreStack, holds large layer artifacts)
- Placeholder SSM parameters

### 2. Trigger Layer Builds

**Single layer:**

```bash
./scripts/trigger-build.sh authorizer-deps 3.13 arm64 dev
```

**All layers:**

```bash
./scripts/build-all.sh dev --parallel --wait
```

### 3. Deploy Consumer Stacks

Consumer stacks reference layers via SSM:

```python
from cdk_constructs import LayerLookupConstruct

# Look up layer by name, version, and architecture
layer = LayerLookupConstruct.from_ssm(
    self, "AuthDeps",
    layer_name="authorizer-deps",
    python_version="3.13",
    architecture="arm64",
    environment="dev",
)

# Attach to Lambda function
lambda_fn = lambda_.Function(
    self, "MyFunction",
    layers=[layer],
    ...
)
```

## SSM Parameter Paths

Layer ARNs are stored at (`{prefix}` is the configured `resource_prefix`, e.g. `ml2`):

```
/{prefix}/{env}/layers/{layer-name}/python{version}/{arch}/arn
```

Examples:

- `/ml2/dev/layers/authorizer-deps/python3.13/arm64/arn`
- `/ml2/dev/layers/shared-utilities/python3.13/arm64/arn`

## Build Configuration

### Supported Python Versions

- Python 3.12
- Python 3.13

### Supported Architectures

- x86_64
- arm64 (Graviton)

### Build Matrix

Each layer creates CodeBuild projects following the `LayerBuildConfig` pattern
(`{prefix}` is the configured `resource_prefix` — never hardcoded):
| Python | Architecture | Project Name Pattern |
|--------|--------------|---------------------|
| 3.13 | x86_64 | {prefix}-{env}-layer-{name}-py313-x86_64 |
| 3.13 | arm64 | {prefix}-{env}-layer-{name}-py313-arm64 |

## Adding a New Layer

### 1. Create Layer Directory

```bash
mkdir -p layers/my-new-layer
```

### 2. Create pyproject.toml

```toml
[project]
name = "my-new-layer"
version = "1.0.0"
description = "My new Lambda layer"
requires-python = ">=3.12"

dependencies = [
    "some-package>=1.0.0",
]

[tool.uv]
dev-dependencies = []
```

### 3. Add to LayerBuildStack

Update `layer_build_stack.py` to include your layer:

```python
from cdk_constructs import LayerBuildMatrixConstruct, LayerBuildMatrixProps

self._my_layer = LayerBuildMatrixConstruct(
    self,
    "MyNewLayer",
    props=LayerBuildMatrixProps(
        layer_names=["my-new-layer"],
        environment=props.environment,
        artifact_bucket=self._storage.artifact_bucket,
    ),
)
```

### 4. Deploy and Build

```bash
npx cdk deploy <prefix>-dev-LayerBuildStack
./scripts/trigger-build.sh my-new-layer 3.13 arm64 dev
```

## Troubleshooting

### Build Fails with "Layer too large"

Lambda layers have a 250MB unzipped limit. Solutions:

- Remove unnecessary dependencies
- Use `--no-compile` to skip .pyc files
- Split into multiple layers

### SSM Parameter Not Found

Ensure the CodeBuild project has completed successfully:

```bash
aws codebuild batch-get-builds --ids <build-id> --query 'builds[0].buildStatus'
```

### Binary Compatibility Issues

If you see errors like "cannot import module", ensure:

1. The layer was built with Lambda compute images (not Amazon Linux)
2. The Python version matches your Lambda function
3. The architecture matches your Lambda function

### Checking Layer Contents

```bash
# Download and inspect a layer
aws lambda get-layer-version-by-arn \
    --arn "arn:aws:lambda:us-east-1:123456789012:layer:my-layer:1" \
    --query 'Content.Location' --output text | xargs curl -o layer.zip

unzip -l layer.zip
```

## Domain Layers

In addition to shared layers, Media Lake uses per-domain Lambda Layers that package each domain's `domain/` and `infra/` directories (plus pip dependencies) into a layer at `/opt/python/`. This separates shared domain logic from handler-specific code, shrinking Lambda ZIPs to handler-only code (~20-100 KB).

### How Domain Layers Work

- Shared code (`domain/models.py`, `infra/repositories.py`, etc.) is built into a layer by CodeBuild.
- Handler code (`api/handler.py`, `workers/{name}/handler.py`) stays in the Lambda ZIP.
- At runtime, `from domain.models import X` resolves from `/opt/python/domain/` (the layer), and handler-local imports resolve from `/var/task/` (the ZIP).

### Domain Layer Directory Structure

```
layers/
├── domain-assets/           # Per-domain layer
│   └── pyproject.toml       # Dependencies (opensearch-py, etc.)
├── domain-nodes/
│   └── pyproject.toml
├── domain-audit/
│   └── pyproject.toml
└── ...                      # full list: LambdaLayers.DOMAIN_LAYER_NAMES in infra/constants.py
```

### Building Domain Layers

Domain layers use the `build-domain-layer.yml` buildspec which:

1. Copies `domain/` and `infra/` from `backend/src/{name}/` into `python/` root
2. Exports and installs pip dependencies from `pyproject.toml` via `uv`
3. Removes `__pycache__/`, `*.dist-info/`, `*.pyc`, `tests/`, `docs/`
4. Creates a ZIP with `python/` as root and publishes as a Lambda Layer Version
5. Stores the layer ARN in SSM Parameter Store

### Scaffold a New Domain Layer

```bash
# Basic domain layer
./scripts/scaffold-domain-layer.sh my-domain

# With OpenSearch dependencies
./scripts/scaffold-domain-layer.sh my-domain --opensearch

# With Neptune dependencies
./scripts/scaffold-domain-layer.sh my-domain --neptune
```

### SSM Parameters for Domain Layers

Domain layer ARNs follow the same SSM pattern as shared layers:

```
/{prefix}/{env}/layers/domain-{name}/python{version}/{arch}/arn
```

In CDK, use `PythonLambdaConstruct.lookup_domain_layer()` to resolve the ARN:

```python
from infra.constructs.compute.python_lambda import PythonLambdaConstruct

layer = PythonLambdaConstruct.lookup_domain_layer(
    self, domain_name="assets", long_prefix=long_prefix, environment=environment,
)
```

## CDK Constructs Reference

| Construct                    | Purpose                                     |
| ---------------------------- | ------------------------------------------- |
| `LayerBuildConfig`           | Configuration dataclass for layer builds    |
| `LayerBuildProjectConstruct` | Single CodeBuild project for one variant    |
| `LayerBuildMatrixConstruct`  | Creates 4 projects per layer (all variants) |
| `LayerLookupConstruct`       | Resolves layer ARN from SSM at deploy time  |
| `LayerStorageConstruct`      | S3 bucket and DynamoDB table for artifacts  |

## Environment Variables in Buildspec

| Variable             | Description                              |
| -------------------- | ---------------------------------------- |
| `LAYER_NAME`         | Layer name (e.g., "authorizer-deps")     |
| `PYTHON_VERSION`     | Python version (e.g., "3.13")            |
| `ARCHITECTURE`       | Target architecture (e.g., "arm64")      |
| `ENVIRONMENT`        | Deployment environment (e.g., "dev")     |
| `SITE_PACKAGES_PATH` | Path for pip install target              |
| `SSM_PATH_PREFIX`    | SSM parameter path prefix                |
| `LAYER_FULL_NAME`    | Full layer name with version/arch suffix |
| `ARTIFACT_BUCKET`    | S3 bucket for large layers               |
