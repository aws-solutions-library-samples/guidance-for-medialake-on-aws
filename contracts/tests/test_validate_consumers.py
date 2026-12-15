"""``validate-consumers.sh`` watches exactly what ``consumers.json`` says it watches.

The script used to carry two hand-copied pathspec lists (the committed diff and the
uncommitted status) beside the manifest's own ``watch`` list. The three drifted:
``contracts/schema/**`` and ``docs/api/schema.yaml`` were watched by the manifest and by
neither copy, so a change to either ran no consumer while the manifest said it would.

The script now derives its pathspecs from the manifest. These tests pin that, and drive
the real change detection in a scratch git repository — a copy of the script run against
a manifest the test controls — because the question is what git matches, not what the
script's text looks like.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = CONTRACTS_DIR / "scripts" / "validate-consumers.sh"
MANIFEST = CONTRACTS_DIR / "consumers.json"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None or shutil.which("git") is None,
    reason="validate-consumers.sh needs jq and git",
)

#: macOS ships bash 3.2 at /bin/bash; running under it proves the script avoids 4.x-only
#: builtins (mapfile, empty-array expansion under set -u). Elsewhere, whatever bash is.
_BASH = "/bin/bash" if Path("/bin/bash").exists() else "bash"


#: The CI variables the script reads to pick its base. Stripped from every run unless a
#: test sets them, so the suite means the same on a laptop and inside a GitLab job.
_CI_VARS = (
    "CI",
    "CI_PIPELINE_SOURCE",
    "CI_MERGE_REQUEST_DIFF_BASE_SHA",
    "CI_COMMIT_REF_NAME",
    "CONTRACTS_BASE_REF",
)


def _run(
    script: Path, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    run_env = {k: v for k, v in os.environ.items() if k not in _CI_VARS}
    run_env.update(env or {})
    return subprocess.run(
        [_BASH, str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=run_env,
    )


def test_the_printed_watch_list_is_the_manifests() -> None:
    result = _run(SCRIPT, "--print-watch")
    assert result.returncode == 0, result.stderr
    watch = json.loads(MANIFEST.read_text())["watch"]
    expected = [f":(glob){entry}" for entry in watch] + [":(glob)contracts/consumers.json"]
    assert result.stdout.splitlines() == expected


def test_the_script_hardcodes_no_watched_path() -> None:
    """A second copy of the list is how the drift happened; there must not be one."""
    code = "\n".join(
        line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    watch = json.loads(MANIFEST.read_text())["watch"]
    copied = [entry for entry in watch if entry.rstrip("/*") in code]
    assert not copied, f"validate-consumers.sh repeats manifest watch entries: {copied}"


# ---------------------------------------------------------------------------
# Real change detection, in a scratch repository
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "HOME": str(repo),
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        },
    )


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    """A repo with the real script, a controlled manifest, and one marker consumer."""
    repo = tmp_path / "repo"
    (repo / "contracts" / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, repo / "contracts" / "scripts" / "validate-consumers.sh")
    (repo / "contracts" / "consumers.json").write_text(
        json.dumps(
            {
                "watch": ["contracts/events/**", "docs/api/schema.yaml", "nodes/*/src/x.py"],
                "consumers": [
                    {
                        "id": "marker",
                        "conformance": {"command": "touch ran.marker", "cwd": "."},
                    }
                ],
            }
        )
    )
    for rel in ("contracts/events/a.json", "docs/api/schema.yaml", "nodes/n/src/x.py", "other.txt"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("v1\n")
    (repo / "nodes/n/deep/src").mkdir(parents=True)
    (repo / "nodes/n/deep/src/x.py").write_text("v1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    return repo


def _ran(repo: Path) -> bool:
    result = _run(repo / "contracts/scripts/validate-consumers.sh", "--base", "HEAD", cwd=repo)
    assert result.returncode == 0, result.stdout + result.stderr
    marker = repo / "ran.marker"
    ran = marker.exists()
    marker.unlink(missing_ok=True)
    return ran


@pytest.mark.parametrize(
    "rel",
    [
        "contracts/events/a.json",
        "docs/api/schema.yaml",  # manifest-only before the derivation
        "nodes/n/src/x.py",
        "contracts/consumers.json",  # always watched
    ],
)
def test_a_change_to_a_watched_path_runs_the_consumers(scratch: Path, rel: str) -> None:
    (scratch / rel).write_text((scratch / rel).read_text() + " ")
    assert _ran(scratch)


def test_a_new_untracked_file_under_a_watched_directory_counts(scratch: Path) -> None:
    (scratch / "contracts/events/new").mkdir()
    (scratch / "contracts/events/new/b.json").write_text("{}")
    assert _ran(scratch)


@pytest.mark.parametrize("rel", ["other.txt", "nodes/n/deep/src/x.py"])
def test_a_change_elsewhere_runs_nothing(scratch: Path, rel: str) -> None:
    """``nodes/*/src/x.py`` is a glob: ``*`` must not cross ``/`` as a bare pathspec's does."""
    (scratch / rel).write_text("v2\n")
    assert not _ran(scratch)


def test_a_manifest_with_no_watch_list_is_refused(scratch: Path) -> None:
    manifest = scratch / "contracts/consumers.json"
    data = json.loads(manifest.read_text())
    data["watch"] = []
    manifest.write_text(json.dumps(data))
    result = _run(scratch / "contracts/scripts/validate-consumers.sh", "--print-watch")
    assert result.returncode == 2
    assert "non-empty" in result.stderr


# ---------------------------------------------------------------------------
# Which base CI uses: every pipeline that gates a promotion runs what it will
# ---------------------------------------------------------------------------

REPO_ROOT = CONTRACTS_DIR.parent


def _head(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo: Path, rel: str, message: str) -> None:
    (repo / rel).write_text((repo / rel).read_text() + message + "\n")
    _git(repo, "commit", "-q", "-am", message)


def _ran_with(repo: Path, *args: str, env: dict[str, str]) -> bool:
    result = _run(repo / "contracts/scripts/validate-consumers.sh", *args, cwd=repo, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    marker = repo / "ran.marker"
    ran = marker.exists()
    marker.unlink(missing_ok=True)
    return ran


def test_a_main_pipeline_runs_every_consumer_even_with_nothing_changed(scratch: Path) -> None:
    """Main's own pipeline diffed main against itself and never ran a consumer."""
    _git(scratch, "update-ref", "refs/remotes/origin/main", "HEAD")
    env = {"CI": "true", "CI_PIPELINE_SOURCE": "push", "CI_COMMIT_REF_NAME": "main"}
    assert _ran_with(scratch, env=env)


def test_an_mr_pipeline_counts_a_contract_change_in_an_earlier_commit(scratch: Path) -> None:
    """The HEAD~1 fallback saw the MR's last commit only; the diff base sees the whole MR."""
    base = _head(scratch)
    _commit(scratch, "contracts/events/a.json", "contract change")
    _commit(scratch, "other.txt", "unrelated last commit")
    env = {
        "CI": "true",
        "CI_PIPELINE_SOURCE": "merge_request_event",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA": base,
    }
    assert _ran_with(scratch, env=env)


def test_an_mr_pipeline_with_no_contract_change_runs_nothing(scratch: Path) -> None:
    base = _head(scratch)
    _commit(scratch, "other.txt", "unrelated")
    env = {
        "CI": "true",
        "CI_PIPELINE_SOURCE": "merge_request_event",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA": base,
    }
    assert not _ran_with(scratch, env=env)


def test_a_base_this_clone_cannot_resolve_runs_every_consumer(scratch: Path) -> None:
    """A shallow clone that lacks the base must fail safe, not diff one commit."""
    _commit(scratch, "other.txt", "unrelated")
    assert _ran_with(scratch, "--base", "0" * 40, env={})


def test_an_explicit_base_wins_over_the_ci_choice(scratch: Path) -> None:
    env = {"CI": "true", "CI_PIPELINE_SOURCE": "push", "CI_COMMIT_REF_NAME": "main"}
    assert not _ran_with(scratch, "--base", "HEAD", env=env)


@pytest.mark.skipif(
    not (REPO_ROOT / ".git").exists(), reason="needs the repository's own git checkout"
)
def test_every_connector_contract_copy_is_watched() -> None:
    """A stale copy under a connector's tests/contract must run the drift checks."""
    copies = sorted(
        str(p.relative_to(REPO_ROOT))
        for p in (REPO_ROOT / "extensions" / "connectors").glob("*/*/tests/contract/**/*")
        if p.is_file()
    )
    assert copies, "no connector carries tests/contract copies"
    pathspecs = _run(SCRIPT, "--print-watch").stdout.splitlines()
    watched = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "--", *pathspecs],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    missing = sorted(set(copies) - set(watched))
    assert not missing, f"connector contract copies outside the watch list: {missing}"
