#!/usr/bin/env bash
# scaffold-domain-layer.sh — Generate pyproject.toml for a new domain layer
#
# Usage:
#   ./scripts/scaffold-domain-layer.sh <domain-name> [--opensearch] [--neptune]
#
# Examples:
#   ./scripts/scaffold-domain-layer.sh assets --opensearch
#   ./scripts/scaffold-domain-layer.sh nodes --opensearch
#   ./scripts/scaffold-domain-layer.sh permissions
#   ./scripts/scaffold-domain-layer.sh pipelines --opensearch --neptune
#

set -euo pipefail

# --- Argument parsing ---
if [ $# -lt 1 ]; then
  echo "Usage: $0 <domain-name> [--opensearch] [--neptune]"
  exit 1
fi

DOMAIN_NAME="$1"
shift

OPENSEARCH=false
NEPTUNE=false

while [ $# -gt 0 ]; do
  case "$1" in
    --opensearch) OPENSEARCH=true ;;
    --neptune)    NEPTUNE=true ;;
    *)
      echo "ERROR: Unknown flag: $1"
      echo "Usage: $0 <domain-name> [--opensearch] [--neptune]"
      exit 1
      ;;
  esac
  shift
done

# --- Resolve repo root (script lives in scripts/) ---
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

DOMAIN_SRC="$REPO_ROOT/backend/src/$DOMAIN_NAME"
LAYER_DIR="$REPO_ROOT/layers/domain-$DOMAIN_NAME"

# --- Validate domain exists ---
if [ ! -d "$DOMAIN_SRC" ]; then
  echo "ERROR: Domain directory does not exist: backend/src/$DOMAIN_NAME"
  exit 1
fi

# --- Validate domain has domain/ or infra/ ---
HAS_DOMAIN=false
HAS_INFRA=false

if [ -d "$DOMAIN_SRC/domain" ]; then
  HAS_DOMAIN=true
fi
if [ -d "$DOMAIN_SRC/infra" ]; then
  HAS_INFRA=true
fi

if [ "$HAS_DOMAIN" = false ] && [ "$HAS_INFRA" = false ]; then
  echo "ERROR: Domain '$DOMAIN_NAME' has neither domain/ nor infra/ subdirectories."
  echo "       This domain is not eligible for domain layer packaging."
  exit 1
fi

# --- Build dependencies list ---
DEPS=""
if [ "$OPENSEARCH" = true ]; then
  DEPS="${DEPS}    \"opensearch-py>=2.4.0\",
    \"requests-aws4auth>=1.2.0\",
"
fi
if [ "$NEPTUNE" = true ]; then
  DEPS="${DEPS}    \"gremlinpython>=3.7.0\",
"
fi

# --- Build sources list ---
SOURCES=""
if [ "$HAS_DOMAIN" = true ]; then
  SOURCES="${SOURCES}    { src = \"backend/src/$DOMAIN_NAME/domain\", dst = \"python/domain\" },
"
fi
if [ "$HAS_INFRA" = true ]; then
  SOURCES="${SOURCES}    { src = \"backend/src/$DOMAIN_NAME/infra\", dst = \"python/infra\" },
"
fi

# --- Capitalize first letter for description ---
CAPITALIZED_NAME="$(echo "$DOMAIN_NAME" | awk '{print toupper(substr($0,1,1)) substr($0,2)}')"

# --- Create layer directory and pyproject.toml ---
mkdir -p "$LAYER_DIR"

cat > "$LAYER_DIR/pyproject.toml" << EOF
[project]
name = "domain-$DOMAIN_NAME"
version = "1.0.0"
description = "$CAPITALIZED_NAME domain layer"
requires-python = ">=3.13"
dependencies = [
$DEPS]

[tool.domain-layer]
sources = [
$SOURCES]
EOF

echo "Created: layers/domain-$DOMAIN_NAME/pyproject.toml"
echo ""
echo "Next steps:"
echo "  1. Register in layers/pyproject.toml workspace members"
echo "  2. Run: cd layers && uv lock"
echo "  3. Build: trigger CodeBuild or run locally"
