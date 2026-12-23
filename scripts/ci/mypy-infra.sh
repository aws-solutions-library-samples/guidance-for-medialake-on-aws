#!/usr/bin/env bash
# Type-check the infra CDK code with the infra venv's mypy (versions from infra/uv.lock).
#
# One command for the mypy pre-commit hook, `make lint` and the CI lint job, so all
# three answer the same question. Checks every tracked file under infra/constructs
# and infra/stacks (the hook's `files` pattern) rather than only the staged ones:
# a change in one module can break the types of another.
set -euo pipefail

REPO="$(git rev-parse --show-toplevel)"
cd "$REPO/infra"

mapfile -t FILES < <(git ls-files 'constructs/*.py' 'stacks/*.py')
[ "${#FILES[@]}" -gt 0 ] || { echo "mypy-infra: no files"; exit 0; }

exec uv run --extra dev mypy \
    --ignore-missing-imports \
    --no-error-summary \
    --disable-error-code=attr-defined \
    --disable-error-code=has-type \
    --config-file=pyproject.toml \
    "${FILES[@]}"
