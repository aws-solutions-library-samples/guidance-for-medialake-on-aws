#!/bin/bash
# Check that Python cache files are not staged for commit

if git diff --cached --name-only | grep -qE '__pycache__|\.pyc$'; then
    echo "Error: Python cache files should not be committed"
    exit 1
fi
exit 0
