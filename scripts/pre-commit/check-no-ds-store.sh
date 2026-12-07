#!/bin/bash
# Check that .DS_Store files are not staged for commit

if git diff --cached --name-only | grep -q '\.DS_Store'; then
    echo "Error: .DS_Store files should not be committed"
    exit 1
fi
exit 0
