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


def _run(script: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [_BASH, str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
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
