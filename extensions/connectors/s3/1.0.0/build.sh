#!/bin/bash
# Build script for the S3 Connector
# This script can be used for local testing before triggering CodeBuild

set -e

VERSION="1.0.0"
CONNECTOR_TYPE="s3"

echo "=== Building S3 Connector $VERSION ==="

# Create package directory
rm -rf package handler.zip
mkdir -p package

# Install dependencies
echo "Installing dependencies..."
pip install -r src/requirements.txt -t package/ --quiet --no-cache-dir

# Copy source files
echo "Copying source files..."
cp -r src/* package/

# Run tests
echo "Running tests..."
pip install pytest --quiet
python -m pytest tests/ -v

# Validate template.yaml
echo "Validating template.yaml..."
python -c "import yaml; yaml.safe_load(open('template.yaml'))"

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
echo "    --project-name connector-s3-dev \\"
echo "    --environment-variables-override name=VERSION,value=$VERSION"
