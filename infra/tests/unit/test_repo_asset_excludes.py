"""Repo-root source assets never walk synth-time scratch directories.

``PlatformTemplateSeeder`` writes its bundle through a sibling scratch directory
(``infra/custom_resources/.seed_platform_templates.staging``) so its OWN asset never
sees a temp name. Every repo-root CodeBuild source asset is a parent of that
directory, though, so without an exclude its walk could list a ``*.tmp`` that a
concurrent synth renamed away an instant later — CI failed a PipelineNodeBuildStack
synth with ``ENOENT ... manifest.json.<pid>.tmp``. These pin the exclude through CDK's
own fingerprinting, so a pattern CDK does not honour cannot pass.
"""

from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk

from constants import AssetStaging


def _fingerprint(root: Path) -> str:
    return cdk.FileSystem.fingerprint(str(root), exclude=list(AssetStaging.REPO_EXCLUDES))


def test_a_staging_dir_is_not_part_of_the_asset(tmp_path: Path) -> None:
    handler = tmp_path / "infra" / "custom_resources" / "seed_platform_templates"
    handler.mkdir(parents=True)
    (handler / "handler.py").write_text("def handler(event, context): ...\n")
    before = _fingerprint(tmp_path)

    scratch = handler.parent / ".seed_platform_templates.staging"
    scratch.mkdir()
    (scratch / "manifest.json.638.871591f4.tmp").write_text("{}")

    assert _fingerprint(tmp_path) == before


def test_the_handler_itself_is_still_part_of_the_asset(tmp_path: Path) -> None:
    # The exclude must not be so broad that it swallows the real sources.
    #
    # CDK caches per-file fingerprints on disk keyed by ``inode|mtime|size``. Two
    # same-length writes to one file within a single mtime tick therefore return
    # the FIRST content's hash for the second — which made this test flaky under
    # a loaded xdist run. The rewrite changes the length so the cache key differs.
    handler = tmp_path / "infra" / "custom_resources" / "seed_platform_templates"
    handler.mkdir(parents=True)
    (handler / "handler.py").write_text("v1\n")
    before = _fingerprint(tmp_path)
    # A different size: a same-size rewrite within one second can fingerprint
    # as unchanged, which made this test flaky.
    (handler / "handler.py").write_text("version two\n")
    assert _fingerprint(tmp_path) != before


def test_a_change_under_aidlc_leaves_the_asset_unchanged(tmp_path: Path) -> None:
    # A record-only commit rebuilds nothing.
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "x.py").write_text("v1\n")
    record = tmp_path / "aidlc" / "spaces" / "default" / "intents" / "i"
    record.mkdir(parents=True)
    (record / "aidlc-state.md").write_text("one\n")
    before = _fingerprint(tmp_path)
    (record / "aidlc-state.md").write_text("two\n")
    (record / "new.md").write_text("added\n")
    assert _fingerprint(tmp_path) == before


def test_a_change_under_backend_still_changes_the_asset(tmp_path: Path) -> None:
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "x.py").write_text("v1\n")
    (tmp_path / "aidlc").mkdir()
    before = _fingerprint(tmp_path)
    # A different size too: CDK's fingerprint cache keys on path, size and mtime,
    # so a same-size rewrite within one second can read as unchanged.
    (tmp_path / "backend" / "x.py").write_text("version two\n")
    assert _fingerprint(tmp_path) != before
