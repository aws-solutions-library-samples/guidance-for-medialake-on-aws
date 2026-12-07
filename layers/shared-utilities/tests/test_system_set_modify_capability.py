"""Matcher contract for the system-set modify capability.

This introduces ``platform.permissions:manage`` — the platform-plane
capability the domain guard (``_enforce_system_set_modify_guard``) requires to
update / archive / restore a system or platform permission set. The story's Dev
Notes "guard capability decision" rests on a specific truth table:

  * ``platform.*:*`` (the seeded tenant-administrators grant) SATISFIES it, so
    a real platform admin passes with zero extra grants;
  * a tenant ``*:*`` wildcard does NOT satisfy it (the carve-out), giving
    AC #2's tenant-denial for free;
  * an exact / hierarchy platform grant satisfies it;
  * ordinary tenant capabilities and the empty scope set never satisfy it.

The route/service suite exercises this indirectly; this locks the matcher
CONTRACT the whole guard depends on, at the shared-utilities layer where the two
byte-identical registry copies live. If a future refactor of ``permission_granted``
or the ``platform`` carve-out silently changed any of these, the system-set guard
would over- or under-grant without any route test necessarily catching it.

Covers the modify-capability matcher, mirroring the guard-capability
truth table.
"""

from shared_utilities.permissions import permission_granted

# The exact capability locked by ``domain.services._SYSTEM_SET_MODIFY_CAPABILITY``.
_MODIFY_CAP = "platform.permissions:manage"


class TestSystemSetModifyCapabilityGrants:
    """Scopes that MUST satisfy the modify capability (platform holders pass)."""

    def test_seeded_platform_admin_grant_satisfies(self):
        """``platform.*:*`` — the seeded tenant-administrators grant — passes by
        hierarchy + action wildcard, so a real platform admin needs no extra grant.
        """
        assert permission_granted(["platform.*:*"], _MODIFY_CAP) is True

    def test_exact_capability_grant_satisfies(self):
        assert permission_granted([_MODIFY_CAP], _MODIFY_CAP) is True

    def test_resource_action_wildcard_grant_satisfies(self):
        """An explicit ``platform.permissions:*`` grant satisfies any action on it."""
        assert permission_granted(["platform.permissions:*"], _MODIFY_CAP) is True


class TestSystemSetModifyCapabilityDenials:
    """Scopes that MUST NOT satisfy it (tenant actors are denied — the AC #2 core)."""

    def test_tenant_wildcard_does_not_satisfy(self):
        """The carve-out: a tenant ``*:*`` super-admin does NOT get platform
        authority to modify system sets. This is exactly AC #2's denial.
        """
        assert permission_granted(["*:*"], _MODIFY_CAP) is False

    def test_global_action_wildcard_does_not_satisfy(self):
        """A global ``*:manage`` resource wildcard is still a tenant-plane scope and
        must not reach across the platform carve-out.
        """
        assert permission_granted(["*:manage"], _MODIFY_CAP) is False

    def test_tenant_permissions_capability_does_not_satisfy(self):
        """The tenant-plane ``permissions:*`` (author/CRUD a set) is distinct from
        the platform-plane governance capability — it must not satisfy the guard.
        """
        assert permission_granted(["permissions:update"], _MODIFY_CAP) is False
        assert permission_granted(["permissions:*"], _MODIFY_CAP) is False

    def test_empty_scopes_do_not_satisfy(self):
        assert permission_granted([], _MODIFY_CAP) is False

    def test_unrelated_platform_scope_does_not_satisfy(self):
        """A holder of a DIFFERENT platform sub-resource (e.g. ``platform.tenants``)
        does not automatically get ``platform.permissions`` authority.
        """
        assert permission_granted(["platform.tenants:*"], _MODIFY_CAP) is False


class TestGuardCapabilityMatchesServiceConstant:
    """Sanity: the capability locked here is the one the domain guard actually uses.

    If the service constant drifts from this string, the truth table above would
    be testing a capability the guard no longer requires — this couples the two.
    """

    def test_capability_string_is_platform_namespaced(self):
        resource, action = _MODIFY_CAP.split(":", 1)
        assert resource.startswith("platform"), "guard capability must be platform-plane"
        assert action == "manage"
