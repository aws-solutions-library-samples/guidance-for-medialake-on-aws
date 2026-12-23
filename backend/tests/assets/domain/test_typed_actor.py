"""R6 — typed actor on the version record.

Pins:
* ``derive_typed_actor`` — the pure rule replacing the overloaded
  ``principal = created_by_run_id or ctx.user_id or "system"``;
* the version row carries ``created_by_type`` through the shared write core
  for all four actor types, and ``project_version_record`` surfaces it;
* identity is never body-supplied — the derivation takes context values plus
  the (separately verified) run id, nothing else.
"""

from __future__ import annotations

import pytest
from domain.metadata_service import (
    VALID_ACTOR_TYPES,
    derive_typed_actor,
    project_version_record,
    record_system_namespace_write,
)

from tests.assets.domain.metadata_fakes import AcceptingValidator


class _FakeRepo:
    """Minimal repo capturing the version row the core writes."""

    def __init__(self):
        self.versions: list[dict] = []
        self.core = {"metadata": {}, "compliance_status": "unvalidated"}

    def find_meta_core(self, tenant_id, asset_id):
        return self.core

    def get_meta_alias(self, tenant_id, asset_id, namespace):
        return None

    def put_meta_version(self, tenant_id, asset_id, namespace, record):
        self.versions.append(record)

    def update_meta_alias(self, tenant_id, asset_id, namespace, updates):
        self.alias_updates = updates

    def update_meta_core(self, tenant_id, asset_id, updates):
        self.core.update(updates)


class _DirectResolver:
    def resolve(self, applied_schemas, namespace):
        return {"write_mode": "direct"}


# ---------------------------------------------------------------------------
# derive_typed_actor — the pure rule
# ---------------------------------------------------------------------------


class TestDeriveTypedActor:
    def test_run_id_wins_as_workflow(self):
        assert derive_typed_actor(
            principal_type="service",
            principal_id="asset-service",
            user_id="u-1",
            run_id="run-42",
        ) == ("workflow", "run-42")

    @pytest.mark.parametrize("ptype", ["user", "api_key", "service"])
    def test_context_principal_type_without_run_id(self, ptype):
        actor_type, principal = derive_typed_actor(
            principal_type=ptype, principal_id="p-1", user_id="u-1", run_id=None
        )
        assert actor_type == ptype
        assert principal == "p-1"

    def test_unknown_principal_type_degrades_to_user(self):
        actor_type, _ = derive_typed_actor(
            principal_type="robot", principal_id="p-1", user_id="u-1", run_id=None
        )
        assert actor_type == "user"

    def test_principal_id_falls_back_to_user_id_then_system(self):
        _, principal = derive_typed_actor(
            principal_type="user", principal_id="", user_id="u-1", run_id=None
        )
        assert principal == "u-1"
        _, principal = derive_typed_actor(
            principal_type="user", principal_id="", user_id="", run_id=None
        )
        assert principal == "system"

    def test_vocabulary_is_exactly_four(self):
        assert set(VALID_ACTOR_TYPES) == {"user", "api_key", "service", "workflow"}


# ---------------------------------------------------------------------------
# The version row through the shared core
# ---------------------------------------------------------------------------


class TestVersionRowCarriesTypedActor:
    def _write(self, *, principal, created_by_type=None, run_id=None):
        repo = _FakeRepo()
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="ns",
            value={"k": "v"},
            principal=principal,
            created_by_type=created_by_type,
            run_id=run_id,
            write_mode_resolver=_DirectResolver(),
            validator=AcceptingValidator(),
        )
        assert len(repo.versions) == 1
        return repo.versions[0]

    def test_api_key_write_without_run_id(self):
        row = self._write(principal="key-123", created_by_type="api_key")
        assert row["created_by_type"] == "api_key"
        assert row["created_by"] == "key-123"
        assert "created_by_run_id" not in row

    def test_workflow_write_with_run_id(self):
        row = self._write(principal="run-9", created_by_type="workflow", run_id="run-9")
        assert row["created_by_type"] == "workflow"
        assert row["created_by_run_id"] == "run-9"

    def test_absent_type_derives_workflow_from_run_id(self):
        row = self._write(principal="run-9", run_id="run-9")
        assert row["created_by_type"] == "workflow"

    def test_absent_type_without_run_id_is_user(self):
        row = self._write(principal="u-1")
        assert row["created_by_type"] == "user"

    def test_bogus_type_is_floored_to_user_at_the_core(self):
        """Even a compromised caller cannot persist an out-of-vocabulary type."""
        row = self._write(principal="u-1", created_by_type="superadmin")
        assert row["created_by_type"] == "user"

    def test_projection_surfaces_created_by_type(self):
        row = self._write(principal="key-123", created_by_type="api_key")
        projected = project_version_record(row)
        assert projected["created_by_type"] == "api_key"
