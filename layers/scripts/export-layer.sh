#!/bin/bash
# Export a specific layer's dependencies to requirements.txt
#
# Usage: ./scripts/export-layer.sh <layer-name>
#
# Example: ./scripts/export-layer.sh shared-utilities
#
# This script uses uv export with --filter flag to generate
# a requirements.txt containing only the specified layer's dependencies.
#

set -e

if [ -z "$1" ]; then
    echo "Usage: $0 <layer-name>"
    echo "Example: $0 shared-utilities"
    echo ""
    echo "Available layers:"
    echo "  - shared-utilities"
    echo "  - media-processing"
    echo "  - data-access"
    exit 1
fi

LAYER_NAME="$1"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAYERS_ROOT="$(dirname "$SCRIPT_DIR")"
OUTPUT_FILE="$LAYERS_ROOT/$LAYER_NAME/requirements.txt"

echo "=== Exporting $LAYER_NAME dependencies ==="
echo "Output: $OUTPUT_FILE"
echo ""

# Change to layers root
cd "$LAYERS_ROOT"

# Check if layer exists
if [ ! -d "$LAYER_NAME" ]; then
    echo "Error: Layer '$LAYER_NAME' not found"
    exit 1
fi

# Export dependencies
uv export --frozen --no-editable --no-dev --package "$LAYER_NAME" -o "$OUTPUT_FILE"

echo ""
echo "✓ Exported to $OUTPUT_FILE"
echo ""
echo "Contents:"
cat "$OUTPUT_FILE"
