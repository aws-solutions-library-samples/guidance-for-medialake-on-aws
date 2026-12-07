"""Redeploy retires a pipeline's legacy per-pipeline trigger role.

Pipelines deployed before trigger roles were shared per tenant still own a
``…-pipe-role-{slug}-{uid}-trigger`` role. Once a redeploy moves the trigger Lambda
onto the tenant role, that role is dead weight — delete it, but never the shared
tenant role, and never fail the deploy over it.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from pipelines.workers.deploy_pipeline import handler as h

TENANT_ROLE = "arn:aws:iam::123456789012:role/mlake-dev-pipe-role-0123456789ab-tenant-trigger"
LEGACY_ROLE = "arn:aws:iam::123456789012:role/mlake-dev-pipe-role-ingest-a6e49ddd2886-trigger"


def _retire(previous: str, current: str = TENANT_ROLE) -> MagicMock:
    provisioner = MagicMock()
    h._retire_legacy_trigger_role(provisioner, tenant_id="t-1", previous=previous, current=current)
    return provisioner


def test_a_legacy_role_is_deleted_once_the_pipeline_moved_off_it():
    provisioner = _retire(LEGACY_ROLE)
    provisioner._delete_iam_role.assert_called_once_with(
        "mlake-dev-pipe-role-ingest-a6e49ddd2886-trigger"
    )


def test_the_shared_tenant_role_is_never_deleted():
    _retire(TENANT_ROLE)._delete_iam_role.assert_not_called()


def test_nothing_happens_on_a_first_deploy_or_an_unchanged_role():
    _retire("")._delete_iam_role.assert_not_called()
    _retire(LEGACY_ROLE, current=LEGACY_ROLE)._delete_iam_role.assert_not_called()


def test_a_failed_delete_does_not_fail_the_deploy():
    provisioner = MagicMock()
    provisioner._delete_iam_role.side_effect = RuntimeError("AccessDenied")
    h._retire_legacy_trigger_role(
        provisioner, tenant_id="t-1", previous=LEGACY_ROLE, current=TENANT_ROLE
    )


def test_the_handler_helper_agrees_with_the_provisioner_classifier():
    from infra.provisioner import PipelineProvisioner

    for arn in (TENANT_ROLE, LEGACY_ROLE):
        assert h._is_tenant_trigger_role(arn) == PipelineProvisioner.is_tenant_trigger_role(arn)
