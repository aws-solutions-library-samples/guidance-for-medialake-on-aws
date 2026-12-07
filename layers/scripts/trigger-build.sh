#!/bin/bash
# Trigger a Lambda Layer build in CodeBuild
#
# Usage: ./trigger-build.sh <layer-name> <python-version> <architecture> [environment]
#
# Arguments:
#   layer-name      Name of the layer (e.g., "shared-utilities")
#   python-version  Python version ("3.13")
#   architecture    Target architecture ("x86_64" or "arm64")
#   environment     Deployment environment (default: "dev")
#
# The resource prefix is resolved dynamically (RESOURCE_PREFIX env var, else
# infra/deploy-config.yaml) — see resolve-resource-prefix.sh. CodeBuild
# projects follow the LayerBuildConfig naming pattern:
#   {resource_prefix}-{environment}-layer-{layer-name}-py{version}-{arch}
#
# Example:
#   ./trigger-build.sh shared-utilities 3.13 arm64 dev
#   RESOURCE_PREFIX=ml2 ./trigger-build.sh shared-utilities 3.13 arm64 dev
#

set -e

# shellcheck source=layers/scripts/resolve-resource-prefix.sh
source "$(cd "$(dirname "$0")" && pwd)/resolve-resource-prefix.sh"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Parse arguments
LAYER_NAME="${1:-}"
PYTHON_VERSION="${2:-}"
ARCHITECTURE="${3:-}"
ENVIRONMENT="${4:-dev}"

# Validate arguments
if [[ -z "$LAYER_NAME" || -z "$PYTHON_VERSION" || -z "$ARCHITECTURE" ]]; then
    echo -e "${RED}Error: Missing required arguments${NC}"
    echo ""
    echo "Usage: $0 <layer-name> <python-version> <architecture> [environment]"
    echo ""
    echo "Arguments:"
    echo "  layer-name      Name of the layer (e.g., 'shared-utilities')"
    echo "  python-version  Python version ('3.13')"
    echo "  architecture    Target architecture ('x86_64' or 'arm64')"
    echo "  environment     Deployment environment (default: 'dev')"
    echo ""
    echo "Example:"
    echo "  $0 shared-utilities 3.13 arm64 dev"
    exit 1
fi

# Validate Python version
if [[ "$PYTHON_VERSION" != "3.13" ]]; then
    echo -e "${RED}Error: Invalid Python version '$PYTHON_VERSION'. Must be '3.13'${NC}"
    exit 1
fi

# Validate architecture
if [[ "$ARCHITECTURE" != "x86_64" && "$ARCHITECTURE" != "arm64" ]]; then
    echo -e "${RED}Error: Invalid architecture '$ARCHITECTURE'. Must be 'x86_64' or 'arm64'${NC}"
    exit 1
fi

# Resolve the resource prefix dynamically (no hardcoded fallback)
RESOURCE_PREFIX="$(resolve_resource_prefix "${ENVIRONMENT}")" || exit 1

# Construct project name — MUST match LayerBuildConfig.project_name
# (infra/constructs/compute/layer_build_config.py):
#   {resource_prefix}-{environment}-layer-{layer_name}-py{version}-{arch}
PY_VERSION_NO_DOT="${PYTHON_VERSION//.}"
PROJECT_NAME="${RESOURCE_PREFIX}-${ENVIRONMENT}-layer-${LAYER_NAME}-py${PY_VERSION_NO_DOT}-${ARCHITECTURE}"

echo -e "${YELLOW}=== Triggering Lambda Layer Build ===${NC}"
echo "Layer Name:      $LAYER_NAME"
echo "Python Version:  $PYTHON_VERSION"
echo "Architecture:    $ARCHITECTURE"
echo "Environment:     $ENVIRONMENT"
echo "Resource Prefix: $RESOURCE_PREFIX"
echo "Project Name:    $PROJECT_NAME"
echo ""

# Check if project exists
echo -e "${YELLOW}Checking if CodeBuild project exists...${NC}"
if ! aws codebuild batch-get-projects --names "$PROJECT_NAME" --query 'projects[0].name' --output text 2>/dev/null | grep -q "$PROJECT_NAME"; then
    echo -e "${RED}Error: CodeBuild project '$PROJECT_NAME' not found${NC}"
    echo "Make sure the LayerBuildStack has been deployed."
    exit 1
fi

# Start the build
echo -e "${YELLOW}Starting build...${NC}"
BUILD_RESULT=$(aws codebuild start-build \
    --project-name "$PROJECT_NAME" \
    --query '{buildId: build.id, buildNumber: build.buildNumber, startTime: build.startTime}' \
    --output json)

BUILD_ID=$(echo "$BUILD_RESULT" | jq -r '.buildId')
BUILD_NUMBER=$(echo "$BUILD_RESULT" | jq -r '.buildNumber')

echo -e "${GREEN}Build started successfully!${NC}"
echo ""
echo "Build ID:     $BUILD_ID"
echo "Build Number: $BUILD_NUMBER"
echo ""

# Get AWS region
REGION=$(aws configure get region 2>/dev/null || echo "us-east-1")

# Construct console URL
CONSOLE_URL="https://${REGION}.console.aws.amazon.com/codesuite/codebuild/projects/${PROJECT_NAME}/build/${BUILD_ID}?region=${REGION}"

echo "Console URL:"
echo "  $CONSOLE_URL"
echo ""
echo -e "${YELLOW}To monitor the build:${NC}"
echo "  aws codebuild batch-get-builds --ids '$BUILD_ID' --query 'builds[0].buildStatus' --output text"
echo ""
echo -e "${YELLOW}To wait for completion:${NC}"
echo "  aws codebuild wait build-complete --ids '$BUILD_ID'"
