"""Tests for the two-lens execution authorization model."""

from __future__ import annotations

import pytest
from domain.authorization import Lens, decide_lens, is_visible, project_for_lens


class TestDecideLens:
    def test_pipeline_read_grants_full_lens(self):
        lens = decide_lens(
            can_read_pipeline=True, readable_asset_ids=set(), involved_asset_ids={"a1"}
        )
        assert lens is Lens.FULL

    def test_asset_read_grants_asset_lens(self):
        lens = decide_lens(
            can_read_pipeline=False,
            readable_asset_ids={"a1"},
            involved_asset_ids={"a1", "a2"},
        )
        assert lens is Lens.ASSET

    def test_no_access_is_none(self):
        lens = decide_lens(
            can_read_pipeline=False,
            readable_asset_ids={"other"},
            involved_asset_ids={"a1"},
        )
        assert lens is Lens.NONE
        assert is_visible(lens) is False

    def test_pipeline_read_wins_even_without_asset(self):
        lens = decide_lens(
            can_read_pipeline=True, readable_asset_ids=set(), involved_asset_ids=set()
        )
        assert lens is Lens.FULL


class TestProjectForLens:
    def _execution(self):
        return {
            "execution_id": "e1",
            "pipeline_id": "p1",
            "pipeline_name": "P",
            "status": "succeeded",
            "start_time": "2026-07-05T00:00:00Z",
            "steps": [{"step_name": "s1"}],
            "timeline": [{"step_name": "s1"}],
            "input_subjects": [{"assetId": "a1"}, {"assetId": "a2"}],
            "produced_assets": [{"assetId": "a3"}],
            "involved_assets": ["a1", "a2", "a3"],
            "trigger_input": {"secret_stuff": "x"},
            "sfn_version_arn": "arn:...:1",
        }

    def test_full_lens_returns_everything(self):
        ex = self._execution()
        assert project_for_lens(ex, Lens.FULL) is ex

    def test_asset_lens_strips_graph_and_cross_asset_structure(self):
        ex = self._execution()
        projected = project_for_lens(ex, Lens.ASSET, viewer_asset_ids={"a1"})
        # Allowed summary fields present.
        assert projected["execution_id"] == "e1"
        assert projected["status"] == "succeeded"
        assert projected["_lens"] == "asset"
        # Denied: no timeline, no graph, no full asset sets, no trigger input.
        assert "steps" not in projected
        assert "timeline" not in projected
        assert "input_subjects" not in projected
        assert "produced_assets" not in projected
        assert "trigger_input" not in projected
        assert "sfn_version_arn" not in projected
        # Only the viewer's OWN involved asset is shown (a1), never a2/a3.
        assert projected["involved_assets"] == ["a1"]

    def test_asset_lens_hides_other_assets(self):
        ex = self._execution()
        projected = project_for_lens(ex, Lens.ASSET, viewer_asset_ids={"a1", "a3"})
        assert set(projected["involved_assets"]) == {"a1", "a3"}
        assert "a2" not in projected["involved_assets"]

    def test_none_lens_raises(self):
        with pytest.raises(PermissionError):
            project_for_lens(self._execution(), Lens.NONE)


# ---------------------------------------------------------------------------
# Per-asset ACL gate + viewer-identity media signing
# ---------------------------------------------------------------------------


class TestAssetContentGate:
    def test_allows_when_asset_readable(self):
        from domain.authorization import can_view_asset_content

        assert can_view_asset_content("a1", readable_asset_ids={"a1", "a2"}) is True

    def test_denies_when_asset_not_readable_even_for_full_lens(self):
        from domain.authorization import can_view_asset_content

        # A pipeline-authorized (full-lens) viewer still can't see an asset whose
        # own ACL denies them — independent gate.
        assert can_view_asset_content("secret-asset", readable_asset_ids={"a1"}) is False


class TestViewerIdentitySigning:
    def test_viewer_identity_ok(self):
        from domain.authorization import assert_viewer_identity_signing

        # No raise when signer == viewer.
        assert_viewer_identity_signing(signer_principal="user-1", viewer_principal="user-1")

    def test_service_role_signing_rejected(self):
        import pytest as _pytest
        from domain.authorization import MediaSigningError, assert_viewer_identity_signing

        with _pytest.raises(MediaSigningError):
            assert_viewer_identity_signing(
                signer_principal="pipeline-service-role", viewer_principal="user-1"
            )


# ---------------------------------------------------------------------------
# WS subscribe authorization (same two-lens rule) + audit
# ---------------------------------------------------------------------------


class TestAuthorizeSubscribe:
    def test_cross_tenant_subscribe_denied(self):
        from domain.authorization import authorize_subscribe

        assert (
            authorize_subscribe(
                "executions:execution:e1",
                connection_tenant="t1",
                resource_tenant="t2",  # different tenant
                can_read_pipeline=True,
                can_read_any_subject_asset=True,
            )
            is False
        )

    def test_full_lens_channel_requires_pipeline_read(self):
        from domain.authorization import authorize_subscribe

        # execution/pipeline channels are full-lens → need pipeline read
        assert (
            authorize_subscribe(
                "executions:execution:e1",
                connection_tenant="t1",
                resource_tenant="t1",
                can_read_pipeline=True,
                can_read_any_subject_asset=False,
            )
            is True
        )
        assert (
            authorize_subscribe(
                "executions:pipeline:p1",
                connection_tenant="t1",
                resource_tenant="t1",
                can_read_pipeline=False,
                can_read_any_subject_asset=True,  # asset read is NOT enough for full-lens
            )
            is False
        )

    def test_asset_channel_accepts_asset_read(self):
        from domain.authorization import authorize_subscribe

        assert (
            authorize_subscribe(
                "executions:asset:a1",
                connection_tenant="t1",
                resource_tenant="t1",
                can_read_pipeline=False,
                can_read_any_subject_asset=True,
            )
            is True
        )

    def test_malformed_channel_denied(self):
        from domain.authorization import authorize_subscribe

        assert (
            authorize_subscribe(
                "not-a-valid-channel",
                connection_tenant="t1",
                resource_tenant="t1",
                can_read_pipeline=True,
                can_read_any_subject_asset=True,
            )
            is False
        )


class TestRedriveAuditEvent:
    def test_builds_audit_payload(self):
        from domain.authorization import redrive_audit_event

        ev = redrive_audit_event(action="resume", execution_id="e1", tenant_id="t1", user_id="u1")
        assert ev == {
            "action": "resume",
            "executionId": "e1",
            "tenantId": "t1",
            "userId": "u1",
            "outcome": "requested",
        }
