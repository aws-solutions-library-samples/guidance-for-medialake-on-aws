#!/bin/bash
# Check that cdk.out files are not staged for commit

if git diff --cached --name-only | grep -q '^cdk\.out/'; then
    echo "Error: cdk.out/ should not be committed"
    exit 1
fi
exit 0
