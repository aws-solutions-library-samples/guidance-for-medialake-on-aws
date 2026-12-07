#!/bin/bash
# scripts/setup-frontend-env.sh
# Automatically setup frontend environment variables from AWS SSM Parameter Store
#
# Usage:
#   ./scripts/setup-frontend-env.sh [environment] [aws-profile]
#
# Examples:
#   ./scripts/setup-frontend-env.sh dev
#   ./scripts/setup-frontend-env.sh dev <profile>
#   ./scripts/setup-frontend-env.sh staging my-profile
#
# This script:
#   1. Copies .env.development.local.example to .env.development.local
#   2. Fetches AWS configuration values from SSM Parameter Store
#   3. Populates the .env.development.local file with actual values
#   4. Provides helpful error messages if AWS CLI is not configured

set -e

# Configuration
ENVIRONMENT="${1:-dev}"
AWS_PROFILE_ARG="${2:-}"
FRONTEND_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../frontend" && pwd)"
REPO_ROOT="$(cd "$FRONTEND_DIR/.." && pwd)"
TEMPLATE_FILE="$FRONTEND_DIR/.env.development.local.example"
TARGET_FILE="$FRONTEND_DIR/.env.development.local"

# Resolve the SSM path prefix from the deployed resource prefix. Stacks write
# parameters under /<resource_prefix>/<environment>/... (e.g. /ml2/dev/...).
# Resolution order (scripts/get-resource-prefix.py): deploy-config.yaml
# per-env override > deploy-config.yaml global > base-config.json.
# Override with RESOURCE_PREFIX=. NO hardcoded fallback — an unresolvable
# prefix aborts instead of silently reading the wrong SSM paths.
RESOURCE_PREFIX="${RESOURCE_PREFIX:-$(python3 "$REPO_ROOT/scripts/get-resource-prefix.py" "$ENVIRONMENT")}"
if [ -z "$RESOURCE_PREFIX" ]; then
    echo "Error: could not resolve RESOURCE_PREFIX (see scripts/get-resource-prefix.py)." >&2
    echo "Set RESOURCE_PREFIX= explicitly or fix infra/deploy-config.yaml." >&2
    exit 1
fi
SSM_PREFIX="/${RESOURCE_PREFIX}/${ENVIRONMENT}"

# Build AWS CLI profile flag
if [ -n "$AWS_PROFILE_ARG" ]; then
    AWS_PROFILE_FLAG="--profile $AWS_PROFILE_ARG"
    export AWS_PROFILE="$AWS_PROFILE_ARG"
else
    AWS_PROFILE_FLAG=""
fi

echo "========================================="
echo "Frontend Environment Setup"
echo "========================================="
echo "Environment: $ENVIRONMENT"
[ -n "$AWS_PROFILE_ARG" ] && echo "AWS Profile: $AWS_PROFILE_ARG"
echo "Target: $TARGET_FILE"
echo ""

# Check if AWS CLI is installed
if ! command -v aws &> /dev/null; then
    echo "❌ Error: AWS CLI is not installed"
    echo "Install: https://aws.amazon.com/cli/"
    exit 1
fi

# Check AWS credentials
if ! aws sts get-caller-identity $AWS_PROFILE_FLAG &> /dev/null; then
    echo "❌ Error: AWS credentials not configured"
    if [ -n "$AWS_PROFILE_ARG" ]; then
        echo "Profile '$AWS_PROFILE_ARG' may not exist or have valid credentials"
    fi
    echo "Run: aws configure"
    exit 1
fi

echo "✓ AWS CLI configured"

# Get AWS region
AWS_REGION=${AWS_REGION:-$(aws configure get region $AWS_PROFILE_FLAG || echo "us-east-1")}
echo "✓ AWS Region: $AWS_REGION"
echo ""

# Function to get SSM parameter
get_ssm_param() {
    local param_name=$1
    local default_value=$2

    value=$(aws ssm get-parameter --name "$param_name" --query 'Parameter.Value' --output text $AWS_PROFILE_FLAG 2>/dev/null || echo "$default_value")
    echo "$value"
}

echo "Fetching configuration from SSM (prefix: ${SSM_PREFIX})..."

# Fetch values from SSM
COGNITO_USER_POOL_ID=$(get_ssm_param "${SSM_PREFIX}/auth/user-pool-id" "")
COGNITO_CLIENT_ID=$(get_ssm_param "${SSM_PREFIX}/auth/user-pool-client-id" "")
COGNITO_IDENTITY_POOL_ID=$(get_ssm_param "${SSM_PREFIX}/auth/identity-pool-id" "")
WS_ENDPOINT=$(get_ssm_param "${SSM_PREFIX}/notifications/websocket-endpoint" "")
API_ENDPOINT=$(get_ssm_param "${SSM_PREFIX}/api-gateway/rest-api-endpoint" "")

echo "✓ Configuration fetched"
echo ""

# Copy template and populate
echo "Creating $TARGET_FILE..."
cp "$TEMPLATE_FILE" "$TARGET_FILE"

# Replace placeholders with actual values
if [ -n "$COGNITO_USER_POOL_ID" ]; then
    sed -i.bak "s|VITE_COGNITO_USER_POOL_ID=.*|VITE_COGNITO_USER_POOL_ID=$COGNITO_USER_POOL_ID|" "$TARGET_FILE"
fi

if [ -n "$COGNITO_CLIENT_ID" ]; then
    sed -i.bak "s|VITE_COGNITO_USER_POOL_CLIENT_ID=.*|VITE_COGNITO_USER_POOL_CLIENT_ID=$COGNITO_CLIENT_ID|" "$TARGET_FILE"
fi

if [ -n "$COGNITO_IDENTITY_POOL_ID" ]; then
    sed -i.bak "s|VITE_COGNITO_IDENTITY_POOL_ID=.*|VITE_COGNITO_IDENTITY_POOL_ID=$COGNITO_IDENTITY_POOL_ID|" "$TARGET_FILE"
fi

if [ -n "$WS_ENDPOINT" ]; then
    sed -i.bak "s|VITE_WS_ENDPOINT=.*|VITE_WS_ENDPOINT=$WS_ENDPOINT|" "$TARGET_FILE"
fi

if [ -n "$API_ENDPOINT" ]; then
    sed -i.bak "s|VITE_DEV_API_TARGET=.*|VITE_DEV_API_TARGET=$API_ENDPOINT|" "$TARGET_FILE"
fi

sed -i.bak "s|VITE_AWS_REGION=.*|VITE_AWS_REGION=$AWS_REGION|" "$TARGET_FILE"

# Remove backup files
rm -f "$TARGET_FILE.bak"

echo "✓ Environment file created and populated"
echo ""
echo "========================================="
echo "Configuration Summary:"
echo "========================================="
echo "AWS Region: $AWS_REGION"
echo "Cognito User Pool: ${COGNITO_USER_POOL_ID:-[not found]}"
echo "Cognito Client: ${COGNITO_CLIENT_ID:-[not found]}"
echo "WebSocket: ${WS_ENDPOINT:-[not found]}"
echo "API Endpoint: ${API_ENDPOINT:-[not found]}"
echo ""

if [ -z "$COGNITO_USER_POOL_ID" ]; then
    echo "⚠️  Warning: Some configuration values not found in SSM"
    echo "   Deploy the infrastructure first: cd infra && cdk deploy --all"
fi

echo ""
echo "✅ Frontend environment ready!"
echo "   Run: cd frontend && pnpm dev"
