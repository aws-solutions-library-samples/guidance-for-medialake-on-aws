#!/bin/bash
set -e

# Invoke the CF template generator Lambda to produce a cross-account satellite
# template. All deployment-specific inputs are REQUIRED parameters — there are
# no hardcoded account IDs, external IDs, or function names.
#
# Usage:
#   RESOURCE_PREFIX=ml2 ENVIRONMENT=dev \
#   TARGET_ACCOUNT_ID=123456789012 EXTERNAL_ID=ml-ext-... REGISTRATION_ID=reg_... \
#   ./generate-cf-template.sh
#
# Optional: REGIONS (default us-east-1), ENABLED_SERVICES (comma-separated,
# default "connectors,pipelines"), DISPLAY_NAME, TENANT_ID (default
# "default"), AWS_PROFILE for credentials.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

: "${TARGET_ACCOUNT_ID:?TARGET_ACCOUNT_ID is required (12-digit satellite account id)}"
: "${EXTERNAL_ID:?EXTERNAL_ID is required (ml-ext-... trust token)}"
: "${REGISTRATION_ID:?REGISTRATION_ID is required (reg_... satellite registration)}"

ENVIRONMENT="${ENVIRONMENT:-dev}"
RESOURCE_PREFIX="${RESOURCE_PREFIX:-$(python3 "$SCRIPT_DIR/get-resource-prefix.py" "$ENVIRONMENT")}"
if [ -z "$RESOURCE_PREFIX" ]; then
  echo "Error: could not resolve RESOURCE_PREFIX (set it explicitly)." >&2
  exit 1
fi

REGIONS="${REGIONS:-us-east-1}"
ENABLED_SERVICES="${ENABLED_SERVICES:-connectors,pipelines}"
DISPLAY_NAME="${DISPLAY_NAME:-Satellite Account}"
TENANT_ID="${TENANT_ID:-default}"
FUNCTION_NAME="${RESOURCE_PREFIX}-${ENVIRONMENT}-cf-template-generator"

# Serialize the payload with json.dumps — shell interpolation into a JSON
# document breaks on quotes/backslashes in values like DISPLAY_NAME, and
# comma-separated inputs (REGIONS, ENABLED_SERVICES) become proper arrays.
PAYLOAD="$(python3 - "$TARGET_ACCOUNT_ID" "$REGIONS" "$ENABLED_SERVICES" \
  "$DISPLAY_NAME" "$TENANT_ID" "$EXTERNAL_ID" "$REGISTRATION_ID" <<'PY'
import json
import sys

target, regions, services, display, tenant, external, registration = sys.argv[1:]
print(json.dumps({
    "target_account_id": target,
    "regions": [item.strip() for item in regions.split(",") if item.strip()],
    "enabled_services": [item.strip() for item in services.split(",") if item.strip()],
    "display_name": display,
    "tenant_id": tenant,
    "external_id": external,
    "registration_id": registration,
}))
PY
)"

echo "Invoking CF template generator (${FUNCTION_NAME})..."
aws lambda invoke \
  --function-name "$FUNCTION_NAME" \
  --payload "$PAYLOAD" \
  --cli-binary-format raw-in-base64-out \
  --no-cli-pager \
  /tmp/cf-template-response.json

echo ""
echo "Response status:"
python3 -c "
import json
with open('/tmp/cf-template-response.json') as f:
    data = json.load(f)
print(f'Status: {data.get(\"status\")}')
print(f'Template URL: {data.get(\"template_url\", \"\")[:100]}')
print(f'External ID: {data.get(\"external_id\")}')
print(f'Stack Version: {data.get(\"stack_version\")}')

# Save the template YAML
template = data.get('template', '')
if template:
    with open('/tmp/medialake-cross-account.yaml', 'w') as f:
        f.write(template)
    print(f'Template saved to /tmp/medialake-cross-account.yaml ({len(template)} chars)')
"
