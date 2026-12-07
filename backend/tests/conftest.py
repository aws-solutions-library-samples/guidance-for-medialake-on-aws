"""Root conftest for backend/tests — normalizes the AWS environment.

WHY THIS EXISTS

46 domain conftests do `os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")`.
`setdefault` only fills in a MISSING key: a key that is present but EMPTY is left
alone. That distinction is not academic: a CI job that sets

    AWS_DEFAULT_REGION: $DEFAULT_AWS_REGION

when `DEFAULT_AWS_REGION` is not defined gets the empty string, so every job runs
with `AWS_DEFAULT_REGION=""`. boto3 then builds
endpoints like `https://dynamodb..amazonaws.com` (note the double dot) and any
test that touches a client fails.

That was invisible for as long as `verify:backend` could not run at all (it had no
`uv` binary, so every domain died at exit 127 before reaching a test). With uv
installed the domains run, and the empty region surfaced as, for one example,
`tests/dashboard`: 45 failed / 186 passed / 77 errors in CI against 308 passed
locally. Reproducible exactly:

    AWS_DEFAULT_REGION="" AWS_REGION="" pytest tests/dashboard
    -> 45 failed, 186 passed, 77 errors

The CI variable now has a fallback, but the suite should not depend on the ambient
environment being sane in the first place — a test run that silently reconfigures
itself based on an operator's shell is a test run you cannot trust. So this
normalizes here, once, for every domain: an empty value is treated as absent.

Deliberately does NOT override a real region. Anyone who exports a specific region
keeps it; only empty/missing is filled in.
"""

import os

# moto's default and what every domain conftest already assumes.
_FALLBACK_REGION = "us-east-1"

for _var in ("AWS_DEFAULT_REGION", "AWS_REGION"):
    if not os.environ.get(_var):
        os.environ[_var] = _FALLBACK_REGION

# Same trap, same reasoning: moto needs credentials to exist, and an empty string
# is not "absent" to botocore. These are never real values — a test that reaches
# AWS for real is a bug, not a credential problem.
for _var, _placeholder in (
    ("AWS_ACCESS_KEY_ID", "testing"),
    ("AWS_SECRET_ACCESS_KEY", "testing"),
):
    if not os.environ.get(_var):
        os.environ[_var] = _placeholder


# ---------------------------------------------------------------------------
# Cross-domain isolation guard
# ---------------------------------------------------------------------------
#
# Domain suites CANNOT share a pytest process: each domain's conftest puts its
# own `backend/src/{domain}` on sys.path, and several domains ship a top-level
# package with the same name (`infra`, `domain`, `workers`, ...). Whichever
# domain imports first wins the module name and every later domain gets the
# wrong code — `pytest tests/entities tests/assets` produced 193 failures and
# 300 errors on a commit where both suites were green individually.
#
# scripts/ci/backend-domain-tests.sh already runs one process per domain, but
# nothing PREVENTED the combined invocation, so it read as a catastrophic
# regression to anyone who tried it. Fail fast and name the cause instead.


def pytest_configure(config):
    """Abort with a named cause when an invocation spans two domains.

    Runs at configure time (before xdist spawns workers) by inspecting the
    invocation's path arguments rather than collected items, so the error is
    a single clear UsageError instead of per-worker internal errors.
    """
    tests_root = os.path.dirname(os.path.abspath(__file__))
    domains: set[str] = set()
    spans_root = False
    saw_path_arg = False
    # ``config.args`` holds only the POSITIONAL test-path args after option
    # parsing (falling back to ini ``testpaths`` when none were given) — unlike
    # the raw ``invocation_params.args``, it never contains option flags or
    # their operands (``--ignore backend/src`` would otherwise read as a path).
    for arg in config.args:
        # Strip any ::nodeid suffix.
        path = str(arg).split("::", 1)[0]
        # CLI args resolve against the invocation dir; ini testpaths fall back
        # to rootdir (which is where pytest resolves them from).
        abspath = os.path.abspath(os.path.join(str(config.invocation_params.dir), path))
        if not os.path.exists(abspath):
            abspath = os.path.abspath(os.path.join(str(config.rootpath), path))
        if not os.path.exists(abspath):
            continue
        saw_path_arg = True
        rel = os.path.relpath(abspath, tests_root)
        if rel == ".":
            spans_root = True
            continue
        if rel.startswith(".."):
            # An ancestor of tests_root (backend/, the repo root, or a bare
            # `pytest .` from either) collects every domain just as surely as
            # a bare tests/ path does. Only a path that CONTAINS tests_root
            # spans it; a sibling (src/, tests_e2e/) does not.
            if tests_root.startswith(abspath + os.sep) or abspath == tests_root:
                spans_root = True
            continue  # outside backend/tests
        first = rel.split(os.sep, 1)[0]
        if os.path.isdir(os.path.join(tests_root, first)):
            domains.add(first)

    # No resolvable path arguments at all — pytest would fall back to rootdir
    # collection, the same catastrophic form as a bare tests/ path.
    if not saw_path_arg:
        spans_root = True

    if spans_root or len(domains) > 1:
        import pytest

        what = (
            "all domains at once (bare/rootward invocation)"
            if spans_root
            else f"multiple domains: {', '.join(sorted(domains))}"
        )
        raise pytest.UsageError(
            f"This invocation would run {what} in one pytest process. "
            "Each domain puts its own backend/src/{domain} on sys.path and their top-level "
            "packages (infra, domain, workers, ...) shadow each other, producing mass "
            "spurious failures (193 failed / 300 errors on a commit where both domains were "
            "green individually). Run one domain per invocation, e.g. "
            "`python -m pytest tests/entities`, or use scripts/ci/backend-domain-tests.sh "
            "which isolates domains into separate processes."
        )
