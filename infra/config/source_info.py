"""Deployed-source provenance (branch + commit) resolved at synth time.

Why this exists
---------------
A deployed Media Lake environment carries no record of WHICH source produced
it. Stacks, Lambdas, and assets say nothing about branch or commit, so
answering "what is deployed in this account?" required out-of-band notes and
was impossible to verify. That matters most in shared dev/UAT accounts, where
several people deploy different branches to the same environment in turn.

``resolve_source_info()`` resolves the identity of the tree being deployed and
``PreDeploymentValidationStack`` publishes it to SSM (see
``SSMPaths.source_branch`` / ``source_commit`` / ``source_revision``), so ANY
deploy path records it: ``make deploy``, a bare ``cdk deploy``, a CI pipeline, and
the CloudFormation/CodeBuild pipeline in ``cicd/`` that deploys from an S3
source bundle with no ``.git`` directory at all.

Resolution order (first hit wins)
---------------------------------
1. ``MEDIALAKE_SOURCE_BRANCH`` / ``MEDIALAKE_SOURCE_COMMIT`` — explicit
   override, for callers that know better than any heuristic.
2. ``CI_COMMIT_REF_NAME`` / ``CI_COMMIT_SHA`` — set by CI. Preferred over git
   because CI checks out a DETACHED HEAD, where ``rev-parse --abbrev-ref HEAD``
   reports ``HEAD`` instead of a branch name.
3. ``build-info.json`` at the repo root — the provenance stamp the release packaging writes
   into every release bundle (``ref`` / ``commit``). This is what makes
   source-bundle deploys work: the ``cicd/`` CloudFormation + CodePipeline
   templates deploy from a ZIP with no ``.git`` directory, so the file the
   packaging step left behind is the only remaining evidence of the source.
4. ``git`` in the repo — the normal local-developer path.
5. ``UNKNOWN`` — no git directory, no bundle stamp, and no hints. Recorded
   explicitly rather than omitted, so a missing parameter never gets mistaken
   for "nothing was deployed".

Deliberately NOT recorded: a deploy timestamp. It would change on every synth,
so every ``cdk diff`` would show these parameters as modified and every deploy
would churn them. Deploy time is already available from the CloudFormation
stack's ``LastUpdatedTime``.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

UNKNOWN = "unknown"

# Values git reports that are not usable branch names: a detached HEAD (CI
# checkouts, `git checkout <sha>`) reports the literal string "HEAD".
_NON_BRANCH_GIT_REFS = frozenset({"", "HEAD"})


@dataclass(frozen=True)
class SourceInfo:
    """Identity of the source tree being deployed.

    Attributes:
        branch: Branch name, or ``"unknown"`` when it cannot be determined.
        commit: Full 40-character commit SHA, or ``"unknown"``.
        dirty: True when the working tree had uncommitted changes at synth
            time. Only ever True for local git deploys; env-var and unknown
            sources cannot report it.
        source: Where the values came from — ``"env"``, ``"ci"``,
            ``"build-info"``, ``"git"``, or ``"unknown"``. Recorded so
            consumers can tell a verified commit from a self-declared one.
    """

    branch: str = UNKNOWN
    commit: str = UNKNOWN
    dirty: bool = False
    source: str = UNKNOWN

    @property
    def short_commit(self) -> str:
        """First 8 characters of the commit, or ``"unknown"``."""
        return UNKNOWN if self.commit == UNKNOWN else self.commit[:8]

    @property
    def revision(self) -> str:
        """Human-readable ``branch@shortsha`` (with ``-dirty`` when unclean).

        This is the one-line form worth showing in a dashboard or CLI.
        """
        rev = f"{self.branch}@{self.short_commit}"
        return f"{rev}-dirty" if self.dirty else rev


def _git(args: list[str], repo_root: Path) -> str | None:
    """Run a read-only git command in ``repo_root``; None if it cannot run.

    Never raises: a synth on a machine without git, or outside a repository,
    must still succeed (it simply records "unknown").
    """
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *args],  # noqa: S607 - git resolved from PATH by design
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _from_env(*names: str) -> str | None:
    """First non-empty value among the given environment variables."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def _from_build_info(repo_root: Path) -> SourceInfo | None:
    """Read ``build-info.json`` written into release bundles by the release packaging.

    Shape (only ``ref`` / ``commit`` are read here)::

        {"version": "...", "commit": "<sha>", "ref": "<branch>", ...}

    Returns None when the file is absent, unreadable, malformed, or carries
    neither field — a broken stamp must fall through to the next source rather
    than abort the synth.
    """
    build_info = repo_root / "build-info.json"
    try:
        with build_info.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None

    branch = str(data.get("ref") or "").strip()
    commit = str(data.get("commit") or "").strip()
    if not branch and not commit:
        return None
    return SourceInfo(
        branch=branch or UNKNOWN,
        commit=commit or UNKNOWN,
        # The release packager sets this when the packager's working tree had
        # uncommitted changes (they are not in the bundle, but the record should say so).
        dirty=data.get("dirty") is True,
        source="build-info",
    )


def resolve_source_info(repo_root: Path | None = None) -> SourceInfo:
    """Resolve the branch/commit of the tree being deployed.

    Args:
        repo_root: Directory to inspect with git. Defaults to the repository
            containing this file.

    Returns:
        A populated :class:`SourceInfo`; never raises, and falls back to
        ``"unknown"`` values when the source cannot be identified.
    """
    if repo_root is None:
        # infra/config/source_info.py -> repo root is three parents up
        repo_root = Path(__file__).resolve().parents[2]

    # 1. Explicit override — for source-bundle pipelines with no .git
    branch = _from_env("MEDIALAKE_SOURCE_BRANCH")
    commit = _from_env("MEDIALAKE_SOURCE_COMMIT")
    if branch or commit:
        return SourceInfo(
            branch=branch or UNKNOWN,
            commit=commit or UNKNOWN,
            source="env",
        )

    # 2. CI — checks out a detached HEAD, so trust CI over git here
    ci_branch = _from_env("CI_COMMIT_REF_NAME")
    ci_commit = _from_env("CI_COMMIT_SHA")
    if ci_branch or ci_commit:
        return SourceInfo(
            branch=ci_branch or UNKNOWN,
            commit=ci_commit or UNKNOWN,
            source="ci",
        )

    # 3. Release-bundle stamp (source-bundle deploys have no .git)
    from_bundle = _from_build_info(repo_root)
    if from_bundle is not None:
        return from_bundle

    # 4. Local git checkout
    git_commit = _git(["rev-parse", "HEAD"], repo_root)
    if git_commit:
        git_branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo_root)
        if git_branch in _NON_BRANCH_GIT_REFS:
            git_branch = None
        # --porcelain prints one line per change; empty output means clean.
        # None (git failed) is NOT dirty — absence of evidence, not evidence.
        status = _git(["status", "--porcelain"], repo_root)
        return SourceInfo(
            branch=git_branch or UNKNOWN,
            commit=git_commit,
            dirty=bool(status),
            source="git",
        )

    # 5. Nothing to go on (unstamped source bundle, exported tree, ...)
    return SourceInfo()
