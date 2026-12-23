"""Pytest configuration for Media Lake infrastructure tests."""

import os
import shutil
import sys
from pathlib import Path

import pytest
from hypothesis import settings

from tests._app_synth import shared_synth_root

# Add infrastructure root to path for imports
infrastructure_root = Path(__file__).parent.parent
sys.path.insert(0, str(infrastructure_root))

repo_root = infrastructure_root.parent

# Add the backend source root so Lambda handler packages
# (e.g. validation.cleanup.handler) are importable in tests.
# Anchored on the REAL repo-root path, not through the tracked
# ``infra/backend -> ../backend`` alias symlink: resolving the same directory by
# two names gives it two sys.path identities and two module instances, and it
# left the suite silently dependent on that symlink existing. See
# infra/repo_paths.py.
backend_src = repo_root / "backend" / "src"
if backend_src.exists():
    sys.path.insert(0, str(backend_src))

# Add Lambda layers to path for testing (at repo root)
shared_utils_layer = repo_root / "layers" / "shared-utilities" / "python"
if shared_utils_layer.exists():
    sys.path.insert(0, str(shared_utils_layer))

# Hypothesis measures each example against a 200ms deadline by default. Most
# property tests here synthesize CDK constructs, which routinely takes 200-300ms
# per example on a loaded machine (xdist runs this suite at -n auto), so the
# deadline fails on machine contention rather than on anything the test asserts.
# Hypothesis reports these as FlakyFailure with "Unreliable test timings!" and
# recommends exactly this. Nine test modules had already opted out individually;
# a profile applies it to all of them instead of a tenth copy of the workaround.
settings.register_profile("infra", deadline=None)
settings.load_profile("infra")


# ``deploy-config.yaml`` is git-ignored — it carries an account-specific admin
# email, so each developer creates their own from the tracked example. Hundreds
# of tests synth stacks and therefore need it, which meant the infra suite could
# never pass anywhere it had not been created by hand: CI reported 208 failures
# and 350 collection errors, all of them "Configuration file not found:
# deploy-config.yaml".
#
# Seeded from ``deploy-config.example.yaml`` when absent, and removed again
# afterwards so a developer's own file is never touched and none is left behind.
# The example is validated by the same Pydantic schema the CDK uses, so this is
# the real contract rather than a test-only fixture.
_DEPLOY_CONFIG = infrastructure_root / "deploy-config.yaml"
_DEPLOY_CONFIG_EXAMPLE = infrastructure_root / "deploy-config.example.yaml"
_SEEDED_DEPLOY_CONFIG = False

if not _DEPLOY_CONFIG.exists() and _DEPLOY_CONFIG_EXAMPLE.is_file():
    _DEPLOY_CONFIG.write_bytes(_DEPLOY_CONFIG_EXAMPLE.read_bytes())
    _SEEDED_DEPLOY_CONFIG = True


def pytest_unconfigure(config):  # noqa: ARG001 — pytest hook signature
    """Remove the seeded deploy config, leaving a real one untouched.

    Also removes the run's shared app synth (``tests/_app_synth.py``). Only the
    controller does so: an xdist worker would delete it under the others.
    """
    if _SEEDED_DEPLOY_CONFIG:
        _DEPLOY_CONFIG.unlink(missing_ok=True)
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        shutil.rmtree(shared_synth_root(), ignore_errors=True)


def pytest_configure(config):
    """Configure pytest environment."""
    # Set environment variables for testing. CI exports AWS_REGION /
    # AWS_DEFAULT_REGION as empty strings when no region var is configured, and
    # setdefault() won't override an existing-but-empty value. Coerce both to a
    # real region so boto3 clients created at module import time (e.g.
    # uploads.utils.dynamodb) don't fail collection with "Invalid endpoint".
    if not os.environ.get("AWS_DEFAULT_REGION"):
        os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
    if not os.environ.get("AWS_REGION"):
        os.environ["AWS_REGION"] = "us-east-1"
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
    os.environ.setdefault("AWS_SECURITY_TOKEN", "testing")
    os.environ.setdefault("AWS_SESSION_TOKEN", "testing")

    # Powertools settings for tests
    os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
    os.environ.setdefault("POWERTOOLS_DEV", "true")
    os.environ.setdefault("POWERTOOLS_LOG_LEVEL", "DEBUG")


@pytest.fixture(scope="session")
def aws_credentials():
    """Mock AWS credentials for moto."""
    os.environ["AWS_ACCESS_KEY_ID"] = "testing"
    os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
    os.environ["AWS_SECURITY_TOKEN"] = "testing"
    os.environ["AWS_SESSION_TOKEN"] = "testing"
    os.environ["AWS_DEFAULT_REGION"] = "us-east-1"


@pytest.fixture
def mock_env(monkeypatch):
    """Fixture to set common environment variables."""

    def _set_env(**kwargs):
        for key, value in kwargs.items():
            monkeypatch.setenv(key, value)

    return _set_env
