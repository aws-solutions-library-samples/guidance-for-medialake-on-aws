"""Tests for domain.representation_service.reclassify_representation (promote path)."""

from unittest.mock import MagicMock

import pytest
from domain.purposes import PurposeForbiddenError
from domain.representation_service import reclassify_representation

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_repo(rep: dict | None) -> MagicMock:
    """Return a mocked repo whose get_representation returns `rep`."""
    repo = MagicMock()
    repo.get_representation.return_value = rep
    # update_representation returns the updated dict (mirroring the real repo)
    repo.update_representation.return_value = {**(rep or {})}
    return repo


def _source_original_rep(**overrides) -> dict:
    """Minimal rep dict that represents a source_original ingestion."""
    base = {
        "representation_id": "rep-abc",
        "asset_id": "asset-1",
        "purposes": ["source/original"],
        "technical": {"codec": "h264", "height": 1080},
        "current_version_id": "ver-1",
        "status": "active",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Happy-path: promote source_original → source_original + original
# ---------------------------------------------------------------------------


def test_promote_keeps_source_original_and_adds_the_delivery_purpose():
    """Core promote use-case: make source bytes servable without un-sourcing them.

    The source purpose must survive — it is the only record of what was actually
    ingested, and nothing else can reconstruct it.
    """
    repo = _make_repo(_source_original_rep())
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )

    assert "source/original" in result["purposes"]
    assert "proxy/viewing" in result["purposes"]


def test_promote_does_not_bump_version():
    """reclassify_representation is a zero-copy operation; the current version stays."""
    repo = _make_repo(_source_original_rep(current_version_id="ver-1"))
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )
    assert result["version_id"] == "ver-1"


def test_promote_source_original_appears_first_in_purposes():
    """source_original must be the first purpose for stable, readable ordering."""
    repo = _make_repo(_source_original_rep())
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )
    assert result["purposes"][0] == "source/original"


def test_technical_is_merged_not_replaced():
    """Caller supplies new technical keys; they must be merged onto existing."""
    repo = _make_repo(_source_original_rep(technical={"codec": "h264", "height": 1080}))
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        technical={"fps": 25, "duration": 120.5},
        repo=repo,
    )
    assert result["technical_changed"] is True

    # Verify the update call received the merged technical dict
    call_kwargs = repo.update_representation.call_args
    updates = (
        call_kwargs.args[3] if len(call_kwargs.args) >= 4 else call_kwargs.kwargs.get("updates", {})
    )
    merged = updates["technical"]
    assert merged["codec"] == "h264"  # original field preserved
    assert merged["height"] == 1080  # original field preserved
    assert merged["fps"] == 25  # new field merged in
    assert merged["duration"] == 120.5  # new field merged in


def test_technical_changed_false_when_no_technical_supplied():
    """technical_changed must be False when no technical arg is passed."""
    repo = _make_repo(_source_original_rep())
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )
    assert result["technical_changed"] is False


def test_status_is_updated_when_supplied():
    """Passing status= should update the rep's status field in the update call."""
    repo = _make_repo(_source_original_rep(status="active"))
    reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        status="archived",
        repo=repo,
    )
    call_kwargs = repo.update_representation.call_args
    updates = (
        call_kwargs.args[3] if len(call_kwargs.args) >= 4 else call_kwargs.kwargs.get("updates", {})
    )
    assert updates["status"] == "archived"


def test_status_preserved_when_not_supplied():
    """If status is not passed, the existing status must be forwarded unchanged."""
    repo = _make_repo(_source_original_rep(status="active"))
    reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )
    call_kwargs = repo.update_representation.call_args
    updates = (
        call_kwargs.args[3] if len(call_kwargs.args) >= 4 else call_kwargs.kwargs.get("updates", {})
    )
    assert updates["status"] == "active"


def test_remove_purposes():
    """remove_purposes drops the specified purpose from the resulting set."""
    repo = _make_repo(_source_original_rep(purposes=["source/original", "proxy/editing"]))
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        remove_purposes=["proxy/editing"],
        repo=repo,
    )
    assert "proxy/editing" not in result["purposes"]
    assert "source/original" in result["purposes"]


def test_return_includes_asset_and_rep_ids():
    """Returned dict must carry asset_id and representation_id."""
    repo = _make_repo(_source_original_rep())
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )
    assert result["asset_id"] == "asset-1"
    assert result["representation_id"] == "rep-abc"


def test_no_version_bump_on_update_call():
    """update_representation must NOT receive a new version key."""
    repo = _make_repo(_source_original_rep(current_version_id="ver-3"))
    reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )
    call_kwargs = repo.update_representation.call_args
    updates = (
        call_kwargs.args[3] if len(call_kwargs.args) >= 4 else call_kwargs.kwargs.get("updates", {})
    )
    assert "version" not in updates and "current_version_id" not in updates


def test_purposes_are_stored_in_registry_order_not_alphabetical():
    """Ordering is the registry's declaration order: source first, most-derived last.

    Registry order rather than alphabetical so a stored list reads in the sequence a
    human thinks about it, and so a diff between two versions is meaningful.
    """
    repo = _make_repo(_source_original_rep(purposes=["master/preservation"]) | {"technical": {}})
    result = reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        repo=repo,
    )
    assert result["purposes"] == ["master/preservation", "proxy/viewing"]


# ---------------------------------------------------------------------------
# Guardrail: forbidden operations must raise PurposeForbiddenError
# ---------------------------------------------------------------------------


def test_adding_master_to_source_original_raises_purpose_forbidden():
    """The source_original invariant forbids adding master."""
    repo = _make_repo(_source_original_rep())
    with pytest.raises(PurposeForbiddenError):
        reclassify_representation(
            "asset-1",
            "rep-abc",
            add_purposes=["master/preservation"],
            repo=repo,
        )


def test_adding_mezzanine_to_source_original_raises_purpose_forbidden():
    """The source_original invariant forbids adding mezzanine."""
    repo = _make_repo(_source_original_rep())
    with pytest.raises(PurposeForbiddenError):
        reclassify_representation(
            "asset-1",
            "rep-abc",
            add_purposes=["master/mezzanine"],
            repo=repo,
        )


def test_forbidden_raises_before_any_repo_write():
    """When the guardrail fires, the repo must not be written."""
    repo = _make_repo(_source_original_rep())
    with pytest.raises(PurposeForbiddenError):
        reclassify_representation(
            "asset-1",
            "rep-abc",
            add_purposes=["master/preservation"],
            repo=repo,
        )
    repo.update_representation.assert_not_called()


# ---------------------------------------------------------------------------
# Missing representation → LookupError
# ---------------------------------------------------------------------------


def test_missing_representation_raises_lookup_error():
    """When get_representation returns None, a LookupError must be raised."""
    repo = _make_repo(None)
    with pytest.raises(LookupError, match="representation not found"):
        reclassify_representation(
            "asset-1",
            "rep-missing",
            add_purposes=["proxy/viewing"],
            repo=repo,
        )


def test_missing_rep_raises_before_any_write():
    """LookupError must fire before touching the repo write path."""
    repo = _make_repo(None)
    with pytest.raises(LookupError):
        reclassify_representation(
            "asset-1",
            "rep-missing",
            repo=repo,
        )
    repo.update_representation.assert_not_called()


def test_get_representation_called_with_correct_args():
    """The service must call get_representation with the right positional args."""
    repo = _make_repo(_source_original_rep())
    reclassify_representation(
        "asset-1",
        "rep-abc",
        add_purposes=["proxy/viewing"],
        tenant_id="t1",
        repo=repo,
    )
    repo.get_representation.assert_called_once_with("t1", "asset-1", "rep-abc")
