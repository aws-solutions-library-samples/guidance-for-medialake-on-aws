"""The one repo-root anchor for the CDK app.

**Why this module exists.** Roughly forty Lambda definitions across the stacks
name their source with a path relative to the REPO ROOT — ``entry="backend/src/
assets/api"``, ``Code.from_asset("backend/src/auth/custom_message")``,
``"extensions/connectors"``. CDK resolves those against the *process working
directory*, so the whole app silently required being invoked from the repo root.
It normally is (``cdk.json`` lives there with ``"app": "python infra/app.py"``),
which is exactly what made the dependency invisible — until someone ran a
command from a subdirectory, got "cannot find asset path", and papered over it
by creating alias symlinks (``infra/layers -> ../layers``,
``backend/backend -> ../backend``, ``layers/layers -> ../layers``). Those
"fixed" one path each while leaving the other thirty-nine broken, never got
committed, and one of them (``layers/layers``) recursed infinitely into itself.

The fix is to stop depending on the working directory at all: :func:`normalize_cwd`
anchors the process on the real repo root, derived from *this file's* location.
Under the sanctioned invocation it is a no-op; from anywhere else it is what
makes the app work instead of needing a symlink. Config loading is already
``__file__``-anchored (``ConfigManager(Path(__file__).parent)`` in ``app.py``),
so after this the app has no working-directory dependency left.

Prefer :func:`repo_path` for NEW asset paths — an absolute path cannot be
misresolved by anything, ever.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["REPO_ROOT", "normalize_cwd", "repo_path"]

#: The repository root — the directory holding ``cdk.json``, ``backend/``,
#: ``layers/`` and ``extensions/``. Derived from this file (``infra/``'s parent),
#: never from the working directory.
REPO_ROOT: Path = Path(__file__).resolve().parent.parent

#: Directories every checkout has. Used to verify the anchor actually points at
#: a repo root rather than somewhere a refactor moved this file to.
_EXPECTED_ENTRIES: tuple[str, ...] = ("cdk.json", "backend", "infra", "layers", "extensions")


def repo_path(*parts: str) -> str:
    """An ABSOLUTE path to ``parts`` under the repo root, as a string.

    Use this for asset paths in new code::

        entry=repo_path("backend", "src", "assets", "api")

    Returns a ``str`` because that is what the CDK asset APIs take.
    """
    return str(REPO_ROOT.joinpath(*parts))


def normalize_cwd() -> Path:
    """Anchor the process on the repo root; return the resolved root.

    Called once at the top of ``infra/app.py``, before any stack is constructed,
    so every repo-root-relative asset path resolves the same way no matter where
    ``cdk`` was invoked from. A no-op when the working directory is already the
    repo root (the normal case), so the sanctioned deploy path is unchanged.

    Raises:
        RuntimeError: when the anchor does not look like a repo root — better a
            named failure here than forty confusing asset-not-found errors, or
            another round of alias symlinks.
    """
    missing = [name for name in _EXPECTED_ENTRIES if not (REPO_ROOT / name).exists()]
    if missing:
        raise RuntimeError(
            f"repo_paths.REPO_ROOT resolved to {REPO_ROOT}, which is missing "
            f"{missing}. This module must live in <repo>/infra/ — if it moved, "
            "fix REPO_ROOT rather than adding path symlinks."
        )
    if Path.cwd().resolve() != REPO_ROOT:
        os.chdir(REPO_ROOT)
    return REPO_ROOT
