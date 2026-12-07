#!/bin/bash
# setup-local.sh - Set up local development environment for Media Lake
#
# Usage: ./scripts/setup-local.sh
#
# This script:
# - Checks prerequisites (Node.js, Python, AWS CLI)
# - Installs Python dependencies
# - Installs Node.js dependencies
# - Installs pre-commit hooks (REQUIRED)

set -e

echo "🚀 Setting up Media Lake local development environment..."
echo ""

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Check prerequisites
check_command() {
    if command -v "$1" &> /dev/null; then
        echo -e "${GREEN}✓${NC} $1 found: $($1 --version 2>&1 | head -n1)"
        return 0
    else
        echo -e "${RED}✗${NC} $1 not found"
        return 1
    fi
}

echo "Checking prerequisites..."
echo ""

MISSING_DEPS=0

check_command "node" || MISSING_DEPS=1
check_command "npm" || MISSING_DEPS=1
check_command "python3" || MISSING_DEPS=1
check_command "pip" || MISSING_DEPS=1
check_command "aws" || echo -e "${YELLOW}⚠${NC} AWS CLI not found (optional for local dev)"

echo ""

if [ $MISSING_DEPS -eq 1 ]; then
    echo -e "${RED}Error: Missing required dependencies. Please install them first.${NC}"
    exit 1
fi

# Install Python dependencies
echo "📦 Installing Python dependencies..."
cd infra
pip install -e ".[dev]" --quiet
cd ..
echo -e "${GREEN}✓${NC} Python dependencies installed"

# Install Node.js dependencies
echo "📦 Installing Node.js dependencies..."
cd frontend
npm install --silent
cd ..
echo -e "${GREEN}✓${NC} Node.js dependencies installed"

# Install pre-commit hooks (REQUIRED)
echo "📦 Installing pre-commit hooks..."
pip install pre-commit --quiet
pre-commit install
pre-commit install --hook-type commit-msg
pre-commit install --hook-type pre-push

# Verify installation
if [ -f .git/hooks/pre-commit ]; then
    echo -e "${GREEN}✓${NC} Pre-commit hooks installed successfully"
else
    echo -e "${RED}❌${NC} Failed to install pre-commit hooks"
    exit 1
fi

# Create .env files if they don't exist
if [ ! -f "frontend/.env.local" ]; then
    echo "📝 Creating frontend/.env.local from example..."
    if [ -f "frontend/.env.development.example" ]; then
        cp frontend/.env.development.example frontend/.env.local
        echo -e "${GREEN}✓${NC} Created frontend/.env.local"
    fi
fi

echo ""
echo -e "${GREEN}✅ Setup complete!${NC} Pre-commit hooks will run automatically on every commit."
echo ""
echo "Quick reference:"
echo "  - Start dev server:        make dev"
echo "  - Run all hooks manually:  pre-commit run --all-files"
echo "  - Bypass hooks (emergency): git commit --no-verify -m 'message'"
echo "  - Update hooks:            pre-commit autoupdate"
echo "  - Deploy infrastructure:   make deploy"
echo "  - Run tests:               make test"
echo ""
