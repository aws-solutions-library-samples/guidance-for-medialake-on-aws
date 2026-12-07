#!/bin/bash
# Local development script for building and testing Lambda layers
#
# Usage: ./scripts/build-layers-local.sh
#
# This script:
# 1. Installs all layer dependencies using uv sync
# 2. Runs ruff check on all layer source code
# 3. Runs pytest on all layer test directories
#

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAYERS_ROOT="$(dirname "$SCRIPT_DIR")"

echo "=== Lambda Layers Local Build ==="
echo "Layers root: $LAYERS_ROOT"
echo ""

# Change to layers root
cd "$LAYERS_ROOT"

# Install dependencies
echo "=== Step 1: Installing dependencies with uv sync ==="
uv sync --all-packages
echo "✓ Dependencies installed"
echo ""

# Run ruff check
echo "=== Step 2: Running ruff check ==="
uv run ruff check .
echo "✓ Linting passed"
echo ""

# Run pytest
echo "=== Step 3: Running pytest ==="
uv run pytest tests/ -v --tb=short
echo "✓ Tests passed"
echo ""

echo "=== Build completed successfully ==="
