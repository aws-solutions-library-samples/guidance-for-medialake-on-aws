#!/bin/bash
# Run vitest for frontend (optional, enabled via PRE_COMMIT_RUN_TESTS=1)

if [ "$PRE_COMMIT_RUN_TESTS" = "1" ]; then
    cd frontend && npm run test -- --run --changed
else
    echo "Skipping tests (set PRE_COMMIT_RUN_TESTS=1 to enable)"
fi
