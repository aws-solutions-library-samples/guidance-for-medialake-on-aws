"""AC #2 / #6: the permit-only AUTHOR gate.

The permit-only *invariant* (``tests/guardrails/test_permit_only_invariant.py``)
proves ``False``-effect entries can never be evaluated at the matcher/resolver/Cedar
layers. This suite proves the complementary AC #2 guarantee: a ``False`` entry is
rejected at **author time**, driven through the **real**
``PermissionsService.create_permission_set`` / ``update_permission_set`` (not a
copied validator, not a mock that re-implements the rule — A-3 discipline), and
nothing is persisted when it is rejected.

We use an in-memory fake repository (a real object honouring the contract the
service calls), never a mock that stubs out the logic under test.
"""

from __future__ import annotations

import pytest
from domain.models import PermissionSet, PermissionSetStatus
from domain.services import PermissionsService
from domain.validation import validate_permit_only

from shared_utilities.exceptions import ValidationError

T = "tenant-1"
U = "user-1"


class FakePermissionsRepository:
    """In-memory permission-set store honouring the slice of the repo contract
    that ``PermissionsService`` create/update actually call. It is a *real*
    object — it persists and returns rows — not a mock that re-implements the
    permit-only rule under test.
    """

    def __init__(self) -> None:
        self._by_id: dict[str, PermissionSet] = {}
        self._by_name: dict[tuple[str, str], PermissionSet] = {}

    def get_permission_set_by_name(self, tenant_id: str, name: str) -> PermissionSet | None:
        return self._by_name.get((tenant_id, name))

    def get_permission_set(self, tenant_id: str, ps_id: str) -> PermissionSet | None:
        ps = self._by_id.get(ps_id)
        if ps is None or ps.tenant_id != tenant_id:
            return None
        return ps

    def create_permission_set(self, ps: PermissionSet) -> None:
        self._by_id[ps.permission_set_id] = ps
        self._by_name[(ps.tenant_id, ps.name)] = ps

    def update_permission_set(self, ps: PermissionSet) -> None:
        # Mirror the DynamoDB repo: it is the repo that increments the version.
        ps.version += 1
        self._by_id[ps.permission_set_id] = ps

    @property
    def size(self) -> int:
        return len(self._by_id)


@pytest.fixture
def repo() -> FakePermissionsRepository:
    return FakePermissionsRepository()


@pytest.fixture
def service(repo: FakePermissionsRepository) -> PermissionsService:
    return PermissionsService(repository=repo)


def _seed(service: PermissionsService, repo: FakePermissionsRepository) -> PermissionSet:
    return service.create_permission_set(
        tenant_id=T,
        name="Editors",
        description="",
        permissions={"assets:read": True},
        user_id=U,
    )


# ---------------------------------------------------------------------------
# The pure rule (single source of truth)
# ---------------------------------------------------------------------------


class TestValidatePermitOnlyRule:
    def test_all_true_accepted(self) -> None:
        validate_permit_only({"assets:read": True, "collections:list": True})

    def test_empty_accepted(self) -> None:
        validate_permit_only({})

    def test_single_false_rejected_naming_the_scope(self) -> None:
        with pytest.raises(ValueError, match="assets:read"):
            validate_permit_only({"assets:read": False})

    def test_all_offending_scopes_named(self) -> None:
        with pytest.raises(ValueError) as exc:
            validate_permit_only(
                {"assets:read": True, "collections:list": False, "teams:read": False}
            )
        msg = str(exc.value)
        assert "collections:list" in msg
        assert "teams:read" in msg
        # The permitted scope is not named as offending.
        assert "'assets:read'" not in msg


# ---------------------------------------------------------------------------
# Through the REAL create path
# ---------------------------------------------------------------------------


class TestCreateRejectsDeny:
    def test_create_with_false_raises_validation_error_field_permissions(
        self, service: PermissionsService, repo: FakePermissionsRepository
    ) -> None:
        with pytest.raises(ValidationError) as exc:
            service.create_permission_set(
                tenant_id=T,
                name="Bad",
                description="",
                permissions={"assets:read": True, "assets:delete": False},
                user_id=U,
            )
        assert exc.value.field == "permissions"
        assert exc.value.status_code == 400
        assert exc.value.error_code == "VALIDATION_ERROR"
        assert "assets:delete" in exc.value.message

    def test_nothing_persisted_when_rejected(
        self, service: PermissionsService, repo: FakePermissionsRepository
    ) -> None:
        with pytest.raises(ValidationError):
            service.create_permission_set(
                tenant_id=T,
                name="Bad",
                description="",
                permissions={"assets:read": False},
                user_id=U,
            )
        assert repo.size == 0

    def test_create_all_true_succeeds_and_persists(
        self, service: PermissionsService, repo: FakePermissionsRepository
    ) -> None:
        ps = service.create_permission_set(
            tenant_id=T,
            name="Good",
            description="",
            permissions={"assets:read": True, "collections:list": True},
            user_id=U,
        )
        assert repo.size == 1
        assert ps.permissions == {"assets:read": True, "collections:list": True}


# ---------------------------------------------------------------------------
# Through the REAL update path
# ---------------------------------------------------------------------------


class TestUpdateRejectsDeny:
    def test_update_with_false_raises_and_does_not_mutate_stored_row(
        self, service: PermissionsService, repo: FakePermissionsRepository
    ) -> None:
        ps = _seed(service, repo)
        original_version = ps.version
        original_perms = dict(ps.permissions)

        with pytest.raises(ValidationError) as exc:
            service.update_permission_set(
                tenant_id=T,
                ps_id=ps.permission_set_id,
                name=None,
                description=None,
                permissions={"assets:read": True, "assets:update": False},
                user_id=U,
            )
        assert exc.value.field == "permissions"
        assert "assets:update" in exc.value.message

        stored = repo.get_permission_set(T, ps.permission_set_id)
        assert stored is not None
        # The deny update never reached the repository: version + perms unchanged.
        assert stored.version == original_version
        assert stored.permissions == original_perms

    def test_update_all_true_succeeds(
        self, service: PermissionsService, repo: FakePermissionsRepository
    ) -> None:
        ps = _seed(service, repo)
        updated = service.update_permission_set(
            tenant_id=T,
            ps_id=ps.permission_set_id,
            name=None,
            description=None,
            permissions={"assets:read": True, "assets:update": True},
            user_id=U,
        )
        assert updated.permissions == {"assets:read": True, "assets:update": True}
        assert updated.status == PermissionSetStatus.ACTIVE
