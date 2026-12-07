#!/bin/bash
# Build all Lambda Layers for all Python versions and architectures.
#
# Discovers and triggers CodeBuild builds for both:
#   - Shared layers: shared-utilities, media-processing, data-access
#   - Domain layers: the per-domain layers registered in
#     LambdaLayers.DOMAIN_LAYER_NAMES (infra/constants.py), the definitive list.
#     Discovery here is dynamic, so any newly registered domain layer is
#     picked up automatically.
#
# Layer CodeBuild projects follow the LayerBuildConfig naming pattern
# (infra/constructs/compute/layer_build_config.py):
#   {resource_prefix}-{environment}-layer-{layer-name}-py{version}-{arch}
#
# The resource prefix is resolved dynamically (RESOURCE_PREFIX env var, else
# infra/deploy-config.yaml) — see resolve-resource-prefix.sh. There is no
# hardcoded prefix.
#
# Discovery is dynamic via `aws codebuild list-projects`, so new layers
# (shared or domain) are picked up automatically once their CodeBuild
# projects are deployed by the LayerBuildStack / CDK.
#
# Usage: ./build-all.sh [environment] [--parallel] [--wait]
#
# Arguments:
#   environment     Deployment environment (default: "dev")
#   --parallel      Run builds in parallel (default: sequential)
#   --wait          Wait for all builds to complete
#
# Example:
#   ./build-all.sh dev --parallel --wait
#

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Default values
ENVIRONMENT="${1:-dev}"
PARALLEL=false
WAIT=false

# Parse flags
shift || true
while [[ $# -gt 0 ]]; do
    case $1 in
        --parallel)
            PARALLEL=true
            shift
            ;;
        --wait)
            WAIT=true
            shift
            ;;
        *)
            echo -e "${RED}Unknown option: $1${NC}"
            exit 1
            ;;
    esac
done

# Layer configurations
PYTHON_VERSIONS=("3.13")
ARCHITECTURES=("x86_64" "arm64")

# Get script directory
SCRIPT_DIR="$(dirname "$0")"

# Resolve the resource prefix dynamically (no hardcoded fallback)
# shellcheck source=layers/scripts/resolve-resource-prefix.sh
source "$(cd "$SCRIPT_DIR" && pwd)/resolve-resource-prefix.sh"
RESOURCE_PREFIX="$(resolve_resource_prefix "${ENVIRONMENT}")" || exit 1
PROJECT_STEM="${RESOURCE_PREFIX}-${ENVIRONMENT}-layer-"

# Arrays to track builds
declare -a BUILD_IDS
declare -a BUILD_NAMES

echo -e "${BLUE}=== Lambda Layer Build All ===${NC}"
echo "Environment:     $ENVIRONMENT"
echo "Resource Prefix: $RESOURCE_PREFIX"
echo "Parallel:        $PARALLEL"
echo "Wait:            $WAIT"
echo ""

# Function to trigger a single build
trigger_build() {
    local layer_name="$1"
    local python_version="$2"
    local architecture="$3"

    local py_version_no_dot="${python_version//.}"
    local project_name="${PROJECT_STEM}${layer_name}-py${py_version_no_dot}-${architecture}"

    echo -e "${YELLOW}Triggering: ${project_name}${NC}"

    # Check if project exists
    if ! aws codebuild batch-get-projects --names "$project_name" --query 'projects[0].name' --output text 2>/dev/null | grep -q "$project_name"; then
        echo -e "${RED}  ⚠ Project not found: ${project_name}${NC}"
        return 1
    fi

    # Start the build
    local build_result
    build_result=$(aws codebuild start-build \
        --project-name "$project_name" \
        --query 'build.id' \
        --output text 2>/dev/null)

    if [[ -n "$build_result" ]]; then
        echo -e "${GREEN}  ✓ Started: ${build_result}${NC}"
        BUILD_IDS+=("$build_result")
        BUILD_NAMES+=("$project_name")
        return 0
    else
        echo -e "${RED}  ✗ Failed to start build${NC}"
        return 1
    fi
}

# Function to get build status
get_build_status() {
    local build_id="$1"
    aws codebuild batch-get-builds --ids "$build_id" --query 'builds[0].buildStatus' --output text 2>/dev/null
}

# Function to wait for a single build
wait_for_build() {
    local build_id="$1"
    local project_name="$2"

    echo -e "${YELLOW}Waiting for: ${project_name}${NC}"

    while true; do
        local status
        status=$(get_build_status "$build_id")

        case "$status" in
            SUCCEEDED)
                echo -e "${GREEN}  ✓ ${project_name}: SUCCEEDED${NC}"
                return 0
                ;;
            FAILED)
                echo -e "${RED}  ✗ ${project_name}: FAILED${NC}"
                return 1
                ;;
            FAULT|STOPPED|TIMED_OUT)
                echo -e "${RED}  ✗ ${project_name}: ${status}${NC}"
                return 1
                ;;
            IN_PROGRESS)
                sleep 10
                ;;
            *)
                echo -e "${YELLOW}  ... ${project_name}: ${status}${NC}"
                sleep 10
                ;;
        esac
    done
}

# Discover layers from CodeBuild projects
echo -e "${BLUE}Discovering layers...${NC}"
LAYERS=()

# List all CodeBuild projects matching this deployment's layer-project stem
PROJECTS=$(aws codebuild list-projects --query "projects[?starts_with(@, '${PROJECT_STEM}')]" --output text 2>/dev/null || echo "")

if [[ -z "$PROJECTS" ]]; then
    echo -e "${RED}No layer build projects found matching '${PROJECT_STEM}*'. Deploy LayerBuildStack first.${NC}"
    exit 1
fi

# Extract unique layer names from project names
for project in $PROJECTS; do
    # Pattern: {resource_prefix}-{environment}-layer-{layer-name}-py{version}-{arch}
    # Extract layer name between the project stem and "-py"
    if [[ "$project" =~ ^${PROJECT_STEM}(.+)-py[0-9]+-[a-z0-9_]+$ ]]; then
        layer_name="${BASH_REMATCH[1]}"
        if [[ ! " ${LAYERS[*]} " =~ " ${layer_name} " ]]; then
            LAYERS+=("$layer_name")
        fi
    fi
done

if [[ ${#LAYERS[@]} -eq 0 ]]; then
    echo -e "${RED}No layers found for environment: ${ENVIRONMENT}${NC}"
    exit 1
fi

echo "Found layers: ${LAYERS[*]}"
echo ""

# Trigger builds
echo -e "${BLUE}Triggering builds...${NC}"
FAILED_TRIGGERS=0

for layer_name in "${LAYERS[@]}"; do
    for python_version in "${PYTHON_VERSIONS[@]}"; do
        for architecture in "${ARCHITECTURES[@]}"; do
            if $PARALLEL; then
                # Run in background
                trigger_build "$layer_name" "$python_version" "$architecture" &
            else
                # Run sequentially
                if ! trigger_build "$layer_name" "$python_version" "$architecture"; then
                    ((FAILED_TRIGGERS++))
                fi
            fi
        done
    done
done

# Wait for parallel triggers to complete
if $PARALLEL; then
    wait
fi

echo ""
echo -e "${BLUE}Build Summary${NC}"
echo "Total builds triggered: ${#BUILD_IDS[@]}"
echo "Failed to trigger: $FAILED_TRIGGERS"
echo ""

# Wait for builds if requested
if $WAIT && [[ ${#BUILD_IDS[@]} -gt 0 ]]; then
    echo -e "${BLUE}Waiting for builds to complete...${NC}"

    SUCCEEDED=0
    FAILED=0

    for i in "${!BUILD_IDS[@]}"; do
        if wait_for_build "${BUILD_IDS[$i]}" "${BUILD_NAMES[$i]}"; then
            ((SUCCEEDED++))
        else
            ((FAILED++))
        fi
    done

    echo ""
    echo -e "${BLUE}=== Final Results ===${NC}"
    echo -e "${GREEN}Succeeded: $SUCCEEDED${NC}"
    echo -e "${RED}Failed:    $FAILED${NC}"

    if [[ $FAILED -gt 0 ]]; then
        exit 1
    fi
else
    echo "Build IDs:"
    for i in "${!BUILD_IDS[@]}"; do
        echo "  ${BUILD_NAMES[$i]}: ${BUILD_IDS[$i]}"
    done
    echo ""
    echo "To wait for completion:"
    echo "  aws codebuild wait build-complete --ids '${BUILD_IDS[*]}'"
fi

echo ""
echo -e "${GREEN}✅ Build-all complete!${NC}"
