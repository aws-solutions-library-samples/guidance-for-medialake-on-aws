#!/bin/bash
# Run pytest for infrastructure (optional, enabled via PRE_COMMIT_RUN_TESTS=1)

if [ "$PRE_COMMIT_RUN_TESTS" = "1" ]; then
    cd infra && pytest --testmon -q
else
    echo "Skipping tests (set PRE_COMMIT_RUN_TESTS=1 to enable)"
fi
