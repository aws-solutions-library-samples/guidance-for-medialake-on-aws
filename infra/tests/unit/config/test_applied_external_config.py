"""applied_external_config trusts a stamp only while the effective file is unchanged."""

from __future__ import annotations

import hashlib

from config.external_source import (
    NO_EXTERNAL_CONFIG,
    STAMP_FILENAME,
    ExternalConfigProvenance,
    applied_external_config,
    stamp_json,
)
from constants import SSMPaths

PROVENANCE = ExternalConfigProvenance(
    bucket="cfg", key="dev.yaml", version_id="v3", etag="e", sha256="a" * 64, size_bytes=10
)


def _write(tmp_path, text: str = "resource_prefix: ext\n", stamp_hash: str | None = None):
    config = tmp_path / "deploy-config.yaml"
    config.write_text(text, encoding="utf-8")
    digest = stamp_hash or hashlib.sha256(text.encode("utf-8")).hexdigest()
    (tmp_path / STAMP_FILENAME).write_text(stamp_json(PROVENANCE, [], [], digest), encoding="utf-8")
    return config


def test_fresh_stamp_is_reported(tmp_path):
    assert applied_external_config(_write(tmp_path)) == "s3://cfg/dev.yaml@v3 sha256:aaaaaaaaaaaa"


def test_stale_stamp_is_ignored(tmp_path):
    config = _write(tmp_path)
    config.write_text("resource_prefix: edited\n", encoding="utf-8")
    assert applied_external_config(config) == NO_EXTERNAL_CONFIG


def test_stamp_without_effective_hash_is_ignored(tmp_path):
    config = _write(tmp_path)
    (tmp_path / STAMP_FILENAME).write_text(stamp_json(PROVENANCE, [], []), encoding="utf-8")
    assert applied_external_config(config) == NO_EXTERNAL_CONFIG


def test_no_stamp(tmp_path):
    config = tmp_path / "deploy-config.yaml"
    config.write_text("a: 1\n", encoding="utf-8")
    assert applied_external_config(config) == NO_EXTERNAL_CONFIG


def test_unreadable_stamp(tmp_path):
    config = _write(tmp_path)
    (tmp_path / STAMP_FILENAME).write_text("{not json", encoding="utf-8")
    assert applied_external_config(config) == NO_EXTERNAL_CONFIG


def test_ssm_path_sits_with_the_source_provenance():
    assert SSMPaths.external_config("ml2", "dev") == "/ml2/dev/source/external-config"
