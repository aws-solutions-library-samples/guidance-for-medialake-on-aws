#!/bin/bash
# Check that lock files are updated when dependencies change
# This is a warning-only check (always exits 0)

STAGED_FILES=$(git diff --cached --name-only)

# Check frontend package.json (supports pnpm-lock.yaml or package-lock.json)
if echo "$STAGED_FILES" | grep -q "^frontend/package\.json$"; then
    if ! echo "$STAGED_FILES" | grep -qE "^frontend/(pnpm-lock\.yaml|package-lock\.json)$"; then
        echo "⚠ Warning: frontend/package.json modified but lock file not staged"
        echo "  Run: cd frontend && pnpm install"
    fi
fi

# Check infrastructure pyproject.toml
if echo "$STAGED_FILES" | grep -q "^infra/pyproject\.toml$"; then
    echo "ℹ Note: infra/pyproject.toml modified - verify dependencies are updated"
fi

exit 0
