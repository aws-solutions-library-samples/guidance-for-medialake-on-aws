#!/bin/bash
# Build and publish the authorizer-deps Lambda layer using CodeBuild
#
# The resource prefix is resolved dynamically (RESOURCE_PREFIX env var, else
# infra/deploy-config.yaml) — see layers/scripts/resolve-resource-prefix.sh.
# CodeBuild projects follow the LayerBuildConfig naming pattern:
#   {resource_prefix}-{environment}-layer-authorizer-deps-py{version}-{arch}
#
# Usage:
#   ./scripts/build-authorizer-layer.sh [environment] [python_version] [architecture]
#
# Examples:
#   ./scripts/build-authorizer-layer.sh dev 3.13 arm64
#   RESOURCE_PREFIX=ml2 ./scripts/build-authorizer-layer.sh prod 3.13 x86_64
#   ./scripts/build-authorizer-layer.sh  # Uses defaults: dev, 3.13, arm64

set -e

# shellcheck source=layers/scripts/resolve-resource-prefix.sh
source "$(cd "$(dirname "$0")/../layers/scripts" && pwd)/resolve-resource-prefix.sh"

# Default values
ENVIRONMENT="${1:-dev}"
PYTHON_VERSION="${2:-3.13}"
ARCHITECTURE="${3:-arm64}"

# Resolve the resource prefix dynamically (no hardcoded fallback)
RESOURCE_PREFIX="$(resolve_resource_prefix)" || exit 1

# Format Python version for project name (3.13 -> 313)
PY_SHORT="${PYTHON_VERSION//./}"

# CodeBuild project name — MUST match LayerBuildConfig.project_name
# (infra/constructs/compute/layer_build_config.py)
PROJECT_NAME="${RESOURCE_PREFIX}-${ENVIRONMENT}-layer-authorizer-deps-py${PY_SHORT}-${ARCHITECTURE}"

echo "🚀 Building authorizer-deps layer..."
echo "   Environment: ${ENVIRONMENT}"
echo "   Python: ${PYTHON_VERSION}"
echo "   Architecture: ${ARCHITECTURE}"
echo "   Project: ${PROJECT_NAME}"
echo ""

# Start the build
echo "📦 Starting CodeBuild project..."
BUILD_ID=$(aws codebuild start-build \
    --project-name "${PROJECT_NAME}" \
    --query 'build.id' \
    --output text)

echo "   Build ID: ${BUILD_ID}"
echo ""

# Wait for build to complete
echo "⏳ Waiting for build to complete..."
while true; do
    STATUS=$(aws codebuild batch-get-builds \
        --ids "${BUILD_ID}" \
        --query 'builds[0].buildStatus' \
        --output text)

    PHASE=$(aws codebuild batch-get-builds \
        --ids "${BUILD_ID}" \
        --query 'builds[0].currentPhase' \
        --output text)

    echo "   Status: ${STATUS} (Phase: ${PHASE})"

    if [ "${STATUS}" = "SUCCEEDED" ]; then
        echo ""
        echo "✅ Build succeeded!"
        break
    elif [ "${STATUS}" = "FAILED" ] || [ "${STATUS}" = "FAULT" ] || [ "${STATUS}" = "STOPPED" ] || [ "${STATUS}" = "TIMED_OUT" ]; then
        echo ""
        echo "❌ Build failed with status: ${STATUS}"
        echo ""
        echo "View logs:"
        echo "   aws codebuild batch-get-builds --ids ${BUILD_ID} --query 'builds[0].logs'"
        exit 1
    fi

    sleep 10
done

# Get the layer ARN from SSM — path shape matches LambdaLayers.SSMPaths
# (infra/constants/_layers.py): /{prefix}/{env}/layers/{name}/python{ver}/{arch}/arn
SSM_PATH="/${RESOURCE_PREFIX}/${ENVIRONMENT}/layers/authorizer-deps/python${PYTHON_VERSION}/${ARCHITECTURE}/arn"
LAYER_ARN=$(aws ssm get-parameter \
    --name "${SSM_PATH}" \
    --query 'Parameter.Value' \
    --output text 2>/dev/null || echo "")

if [ -n "${LAYER_ARN}" ] && [ "${LAYER_ARN}" != "arn:aws:lambda:PLACEHOLDER:000000000000:layer:placeholder:1" ]; then
    echo ""
    echo "📋 Layer ARN: ${LAYER_ARN}"
    echo "   SSM Path: ${SSM_PATH}"
else
    echo ""
    echo "⚠️  Layer ARN not found in SSM. Check CodeBuild logs."
fi

echo ""
echo "🎉 Done! You can now deploy stacks that use this layer."
