"""The environment a test hands to an ``app.py`` synth subprocess.

Several test modules set ``CDK_DEFAULT_ACCOUNT`` in ``os.environ`` at import time so
their in-process stacks have an account. That value is process-wide, so a full-app
synth that inherits ``os.environ`` sees it as the caller's account. When the local
``deploy-config.yaml`` binds an environment to a real account,
``config.deploy_selection.resolve_environment_account`` then skips that environment
as "credentials for another account", and ``app.py`` exits 0 having synthesized no
stacks — every assertion downstream fails with "no such stack". Whether it happens
depends only on which modules xdist collected into the same worker first.

A test synth is an offline synth: no caller account, so a bound environment resolves
to its bound account and an unbound one to ``MEDIALAKE_SYNTH_ACCOUNT``.

CI has no ``deploy-config.yaml`` binding, so every environment there is unbound. Without
the leaked caller account an unbound environment needs ``MEDIALAKE_SYNTH_ACCOUNT`` or
bucket naming refuses to proceed ("account_id unresolved"), so a placeholder is supplied
when the caller has not set one.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

#: Caller identity a test module may have leaked into ``os.environ``.
_CALLER_ACCOUNT_KEYS = ("CDK_DEFAULT_ACCOUNT",)

#: Naming-only placeholder for an unbound environment, as the CI synth job uses.
_PLACEHOLDER_SYNTH_ACCOUNT = "111122223333"


def inherited_env() -> dict[str, str]:
    """``os.environ`` without the caller account, for an ``app.py`` subprocess."""
    env = {k: v for k, v in os.environ.items() if k not in _CALLER_ACCOUNT_KEYS}
    env.setdefault("MEDIALAKE_SYNTH_ACCOUNT", _PLACEHOLDER_SYNTH_ACCOUNT)
    return env


# ---------------------------------------------------------------------------
# One full-app synth per pytest run, shared by every test module and xdist worker
# ---------------------------------------------------------------------------
# About twenty modules each ran ``app.py`` in their own subprocess (45 to 80 s per
# synth under load) to read the same default assembly. ``shared_app_assembly`` runs
# it once per pytest run: the first caller synthesizes under an exclusive file lock,
# every other caller (any module, any xdist worker) reads the finished directory.
# The controller process removes it in ``tests/conftest.py::pytest_unconfigure``.
#
# shortcut: fcntl locking, so POSIX only (Linux CI and macOS dev boxes); switch to a
# lock library if the suite must run on Windows. Tests that need a different synth
# (another region, extra context) keep their own subprocess, as test_regional_synth does.


def shared_synth_root() -> Path:
    """The per-run directory that holds the shared assembly.

    Keyed by the controller's pid: an xdist worker is its child, so both resolve to
    the same directory, and a plain (non-xdist) run keys by its own pid.
    """
    controller_pid = os.getppid() if os.environ.get("PYTEST_XDIST_WORKER") else os.getpid()
    return Path(tempfile.gettempdir()) / f"ml-infra-synth-{controller_pid}"


def shared_app_assembly() -> Path:
    """Synthesize the real app once per pytest run and return its assembly directory."""
    root = shared_synth_root()
    root.mkdir(mode=0o700, exist_ok=True)
    outdir = root / "assembly"
    done = root / ".done"
    infra_root = Path(__file__).resolve().parent.parent
    with open(root / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not done.exists():
            result = subprocess.run(
                [sys.executable, str(infra_root / "app.py")],
                cwd=infra_root,
                env={**inherited_env(), "CDK_OUTDIR": str(outdir), "JSII_DEPRECATED": "quiet"},
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, (
                f"synthesizing app.py failed (exit {result.returncode}):\n"
                f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
            )
            assert (outdir / "manifest.json").exists(), f"no cloud assembly at {outdir}"
            done.write_text("ok")
    return outdir


def shared_stack_template(stack_name: str) -> dict:
    """The synthesized template of one stack (``"UploadsServiceStack"``) from the shared synth."""
    matches = sorted(shared_app_assembly().glob(f"*-{stack_name}.template.json"))
    assert len(matches) == 1, (
        f"expected one {stack_name} template, found {[m.name for m in matches]}"
    )
    return json.loads(matches[0].read_text(encoding="utf-8"))


def is_residue_sweep_policy(stack: str, logical_id: str) -> bool:
    """True for a policy of a residue sweep Lambda role (validation or deprovision stack).

    The sweep deletes (validation) or empties (deprovision) this environment's platform
    buckets, so its role holds object delete actions on the whole of each named bucket.
    That is the one sanctioned whole-bucket grant; the bucket-grant guards skip it and
    nothing else. The role is scoped to this environment's named buckets, never
    account-wide.
    """
    return (
        stack.endswith(("deployment-validation", "DeprovisionStack"))
        and "ResidueLambdaServiceRole" in logical_id
    )
