#!/bin/bash
# Build script for Azure Blob Storage Connector 1.0.0
# This script can be used for local testing before triggering CodeBuild

set -e

VERSION="1.0.0"
CONNECTOR_TYPE="azure-blob"
VERSION_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$VERSION_DIR/../../../.." && pwd)"

echo "=== Building Azure Blob Storage Connector $VERSION ==="
cd "$VERSION_DIR"

# Create package directory
rm -rf package test-deps handler.zip
mkdir -p package

# Install dependencies (none are bundled: the runtime, the Powertools layer and the
# shared-utilities layer provide them — see src/requirements.txt)
echo "Installing dependencies..."
pip install -r src/requirements.txt -t package/ --quiet --no-cache-dir

# Copy source files
echo "Copying source files..."
cp -r src/* package/

# Run tests. Test-only dependencies go to test-deps/, never into handler.zip; the tests
# import the repository's shared-utilities source, which the deployed layer is built from.
echo "Running tests..."
mkdir -p test-deps
pip install pytest -r tests/requirements.txt -t test-deps/ --quiet --no-cache-dir
PYTHONPATH="$VERSION_DIR/test-deps:$VERSION_DIR/src:$VERSION_DIR:$REPO_ROOT/layers/shared-utilities/python" \
    python -m pytest tests/ -v

# Validate template.yaml
echo "Validating template.yaml..."
PYTHONPATH="$VERSION_DIR/test-deps" python -c "import yaml; yaml.safe_load(open('template.yaml'))"

# Clean up __pycache__ and .pyc files
echo "Cleaning up..."
find package -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find package -name '*.pyc' -delete 2>/dev/null || true

# Create ZIP
echo "Creating handler.zip..."
cd package
zip -r ../handler.zip . -x '*.pyc' '__pycache__/*' -q
cd ..

# Calculate hash
S3_HASH=$(shasum -a 256 handler.zip | cut -d' ' -f1)
echo "SHA256: $S3_HASH"

echo ""
echo "=== Build Complete ==="
echo "Artifact: handler.zip"
echo "Size: $(ls -lh handler.zip | awk '{print $5}')"
echo ""
echo "To deploy, trigger CodeBuild with:"
echo "  aws codebuild start-build \\"
echo "    --project-name connector-$CONNECTOR_TYPE-dev \\"
echo "    --environment-variables-override name=VERSION,value=$VERSION"
