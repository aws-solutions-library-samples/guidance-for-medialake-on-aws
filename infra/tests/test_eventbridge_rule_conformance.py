"""Conformance: every EventBridge rule matches an emitted detail-type.

Thin pytest wrapper over ``scripts/pre-commit/check-eventbridge-rule-conformance.py``
so the "no rule subscribes to nothing" check runs in the ``cd infra && pytest
tests/`` verification bar (and in CI/pre-commit). The heavy lifting — AST
parsing of ``infra/`` rule patterns and building the emitted-detail-type
universe — lives in the shared script; this file just asserts it reports no
orphan rules and exercises its detection semantics.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CHECK_PATH = _REPO_ROOT / "scripts" / "pre-commit" / "check-eventbridge-rule-conformance.py"


def _load_check_module():
    spec = importlib.util.spec_from_file_location("eb_rule_conformance", _CHECK_PATH)
    assert spec and spec.loader, f"cannot load {_CHECK_PATH}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_check = _load_check_module()


def test_no_eventbridge_rule_subscribes_to_nothing():
    """Every media-lake.*-sourced rule pattern matches an emitted detail-type."""
    violations = _check.check()
    assert not violations, "Orphan EventBridge rule(s) found:\n" + "\n".join(violations)


def test_the_path_removal_detail_type_is_not_emitted():
    """Profiles and mounts are gone, and so is the event that announced a mount removal."""
    emitted = _check.collect_emitted_detail_types()
    assert "PathRemovalRequested" not in emitted


def test_deleted_legacy_detail_types_are_not_emitted():
    """Greenfield: the deleted legacy names must not resurface as emitted.

    A rule pattern referencing either would then be flagged as an orphan.
    """
    emitted = _check.collect_emitted_detail_types()
    assert "SchemaUpdated" not in emitted
    assert "SchemaPublished" not in emitted
    # Retired with the legacy schema model.
    for retired in (
        "SchemaCreated",
        "SchemaDefinitionUpdated",
        "SchemaVersionPublished",
        "SchemaDeprecated",
        "SchemaArchived",
        "NamespaceConfigUpdated",
    ):
        assert retired not in emitted, retired
    assert "SchemaDeleted" not in emitted
    assert "MetaVersionAliasUpdated" not in emitted


def test_canonical_metadata_alias_is_emitted():
    """The canonical MetadataAliasUpdated name is discovered as emitted."""
    emitted = _check.collect_emitted_detail_types()
    assert "MetadataAliasUpdated" in emitted


def test_positional_publish_detail_is_an_emitter(tmp_path):
    """``publish_detail(source, detail_type, ...)`` declares its second argument.

    Several workers emit this way (connectors health/ingest, the nodes async-job
    webhook); before the collector understood the shape their rules read as
    orphans. (The original motivating case, the websocket ack action's
    ``NotificationAcked``, has since been deleted along with the ack path.)
    """
    src = tmp_path / "emitter.py"
    src.write_text(
        "from shared_utilities.events import publish_detail\n"
        "publish_detail('media-lake.example', 'ExampleHappened', {}, tenant_id='t')\n"
    )
    assert "ExampleHappened" in _check._collect_python_emitters(src)


def test_the_s3_connectors_own_publisher_is_an_emitter(tmp_path):
    """``_publish_connector_event(detail_type, detail)`` declares its first argument.

    The S3 connector Worker publishes through its own helper; ``AssetVersionRestoreFailed``
    read as an orphan until the collector understood the shape, though the connector
    has always emitted it.
    """
    src = tmp_path / "handler.py"
    src.write_text("_publish_connector_event('AssetVersionRestoreFailed', {'error': 'x'})\n")
    assert "AssetVersionRestoreFailed" in _check._collect_python_emitters(src)
    assert "AssetVersionRestoreFailed" in _check.collect_emitted_detail_types()
