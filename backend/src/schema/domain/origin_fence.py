"""The origin fence: a system block may not include a tenant-origin field.

**Why this is a fence and not a preference.** A system block is mounted by every profile
that carries it — the core three are mounted nine times each — so one
tenant-origin field inside one system block appears in every tenant's compiled artifact.
That is a cross-tenant disclosure with no route to it: the field's *name* leaks (it is the
JSON property, the mapping path and the query key), and every other tenant gains a governed
path they cannot write and did not ask for.

**Enforced on ``Field.origin``, not by partition inference and not by convention.**
The distinction matters twice:

* *Not the partition.* Inferring ownership from where a row is stored breaks for the
  portable ids — the whole point of a portable id is that the same field
  can be referenced from elsewhere — and it silently answers "system" for any field whose
  partition the caller happened to choose.
* *Not convention.* The client-side rule hides tenant fields from
  system-block pickers. A picker that merely hides them still lets a crafted request
  reference one, which is why the plan's risk table says "**both, not either**".

**Where extension actually goes.** A tenant reaches a system block through its declared
extension slot and nowhere else. That is what keeps the disjoint-namespace property
true, and what makes platform field additions unconditionally safe — the platform can add a
field to a system block knowing no tenant field can collide with the name.

Every function here takes **resolved fields**, never ids, because origin is an attribute of
the field record. A caller holding only ``BlockFieldReference`` objects cannot answer the
question and has to resolve first; refusing to guess is the point.

"""

from __future__ import annotations

from collections.abc import Iterable

from domain.errors import TenantFieldInSystemBlockError, TenantMayNotMutateSystemRecordError
from domain.records import Block, Field
from domain.vocabulary import Origin

__all__ = [
    "assert_block_fields_respect_origin",
    "assert_reference_is_permitted",
    "assert_tenant_may_mutate",
    "owning_tenant_for",
    "partition_by_origin",
    "visible_fields_for_block",
]


def owning_tenant_for(record: object, *, caller_tenant_id: str, system_tenant_id: str) -> str:
    """The partition a record's own rows belong to — its OWNER's, never the caller's.

    **A write must land where the record lives.** A system-origin record lives in the shared
    system partition; writing an edit of it under the acting admin's tenant does not update it,
    it creates a SHADOW that only that tenant sees, and the repository merge then serves that
    tenant a different definition of a shared record than every other tenant gets.

    Observed on a fresh deployment, and the damage was worse than a stale name. A platform admin
    renamed the seeded ``video`` profile through ``PATCH /schemas/profiles/{id}``; the row landed
    under ``TENANT#default`` and the profile came back with **no mounts at all**. Nothing was lost
    — the nine mount rows were still in the system partition — but ``get_profile`` reads mounts
    from the partition the profile row came from, which is the correct rule and is precisely what
    made the shadow empty. So the merge's own guard turned against it: one edit silently reduced a
    nine-mount profile to a profile that composes to nothing, for one tenant, with a ``200``.

    This is the write-side counterpart of the read-side rule ``permissions.read_tenant_for_record``
    already states for previously seeded schemas. Stated as its own function because a caller that has
    just passed :func:`assert_tenant_may_mutate` has established it MAY write, and the very next
    question — *where* — was the one nothing answered.

    Args:
        record: Any catalog record carrying an ``origin``.
        caller_tenant_id: The acting tenant, used for anything the platform does not own.
        system_tenant_id: The shared-partition sentinel, passed in rather than imported so this
            module stays free of infrastructure constants.

    Returns:
        ``system_tenant_id`` for a system-origin record, otherwise ``caller_tenant_id``.
    """
    if getattr(record, "origin", None) is Origin.SYSTEM:
        return system_tenant_id
    return caller_tenant_id


def assert_tenant_may_mutate(
    record: object,
    *,
    record_kind: str,
    record_id: str,
    has_platform_authority: bool = False,
) -> None:
    """Refuse a tenant's attempt to mutate a SYSTEM-origin catalog record.

    **Why this exists, stated plainly: making system records readable made them writable.**

    The catalog is seeded once into ``TENANT#SYSTEM`` and every tenant sees it through a
    repository merge (``_get_with_system_fallback`` / ``_list_with_system``), which is what
    replaced per-tenant copies of the same 59 fields, 14 blocks and 9 profiles. Before that
    merge, ``_load_profile(tenant, <a system profile id>)`` returned ``None`` and every route
    answered ``404`` — so the mutation routes were fenced by accident, by the record simply not
    being visible.

    The merge removed that accident and nothing replaced it. A tenant could then ``PATCH`` a
    system profile, add a mount to it, or edit a system block, and the write would land in the
    tenant's own partition: a tenant-owned row shadowing a platform record, at a sort key the
    platform seeder will collide with on its next additive run. Worse for reads — the shadow
    wins the merge, so one tenant's edit silently redefines what that tenant sees of the shared
    catalog, and the platform loses the guarantee that a system block means the same thing
    everywhere. That guarantee is what makes platform field additions unconditionally safe
    (see this module's header), so it is not a nicety.

    **Keyed on ``origin``, consistent with the rest of this module.** Not on the
    partition the row came back from: a portable id is *meant* to be referenced from
    elsewhere, and partition inference answers "system" for whatever partition the caller
    happened to read. ``origin`` is an attribute of the record and travels with it.

    Args:
        record: Any catalog record carrying an ``origin``. A record without one is treated as
            tenant-owned and permitted — this fence refuses only what it can positively
            identify as system-defined, so a new record type cannot be locked out by omission.
        record_kind: Human word for the error message (``"profile"``, ``"block"``, ``"field"``).
        record_id: The id, so the message names what was refused.
        has_platform_authority: Whether the caller may act on the platform's behalf. The
            platform authors this catalog, so it must be able to edit it through the same
            routes tenants read it through; the fence is about tenants, not about the record
            being frozen. Defaults to ``False`` so a call site that forgets the check refuses
            rather than permits.

    Raises:
        TenantMayNotMutateSystemRecordError: ``403 SCHEMA-007``. A 403 and not a 404: the
            record genuinely exists and the caller is allowed to read it, so pretending it is
            absent would send an author looking for a missing id instead of telling them the
            catalog is platform-owned.
    """
    if has_platform_authority:
        return
    if getattr(record, "origin", None) is not Origin.SYSTEM:
        return
    raise TenantMayNotMutateSystemRecordError(
        f"Cannot modify {record_kind} {record_id!r}: it is system-defined and shared by every "
        "tenant. Compose it instead — mount it on a profile you own, or extend it through its "
        "declared extension slot."
    )


def partition_by_origin(fields: Iterable[Field]) -> tuple[list[Field], list[Field]]:
    """Split resolved fields into ``(system, tenant)``.

    Returned as two lists rather than a filter so a caller can report *both* sides. The
    difference is what a useful error message is made of — "these three are tenant-owned"
    beats "one of your fields is invalid".
    """
    system: list[Field] = []
    tenant: list[Field] = []
    for field in fields:
        (system if field.origin is Origin.SYSTEM else tenant).append(field)
    return system, tenant


def assert_block_fields_respect_origin(block: Block, fields: Iterable[Field]) -> None:
    """Refuse a system block whose resolved fields include a tenant-origin one.

     Args:
         block: The owning block. Its ``origin`` decides whether the fence applies.
         fields: The **resolved** ``Field`` records the block's version references.

     Raises:
         TenantFieldInSystemBlockError: ``SCHEMA-062`` — one or more referenced fields are
             tenant-owned and the block is a system block.

     A **tenant** block may reference a system field freely, and that asymmetry is
     deliberate: referencing a canonical system field is exactly what the registry is for,
    and it is what makes a query written against ``technical.audio.sampleRate``
     portable. The fence runs one way because the harm runs one way.
    """
    if block.origin is not Origin.SYSTEM:
        return

    _system, tenant = partition_by_origin(fields)
    if not tenant:
        return

    offenders = ", ".join(f"{f.field_id} (owner {f.owner_tenant_id or '<unset>'})" for f in tenant)
    raise TenantFieldInSystemBlockError(
        f"System block {block.namespace!r} references {len(tenant)} tenant-origin "
        f"field(s): {offenders}. A system block is mounted by every profile that "
        "carries it, so a tenant field inside one appears in every tenant's compiled "
        f"artifact. Tenant additions reach a system block through its extension slot "
        f"({block.extension_slot!r}) and nowhere else (SCHEMA-062)."
    )


def assert_reference_is_permitted(block: Block, field: Field) -> None:
    """The single-field form, for the authoring path.

    Separate from the batch check because the two run at different moments and a caller
    that only had the batch version would be tempted to defer: adding a reference is when
    an author can still be told which field is wrong, whereas publish is when the block is
    otherwise complete. Both call the same rule, so they cannot disagree.
    """
    assert_block_fields_respect_origin(block, [field])


def visible_fields_for_block(block: Block, fields: Iterable[Field]) -> list[Field]:
    """The fields a picker may offer when authoring this block (the server half).

    For a system block this is the system-origin fields **only** — excluded entirely, not
    returned-and-flagged. A shown-and-disabled entry still discloses the tenant field's
    name, and the name is the thing being protected: it is the JSON property, the
    mapping path and the mention alias.

    This is the same rule as :func:`assert_block_fields_respect_origin`, read forwards
    instead of backwards, which is what keeps the client's offer and the server's refusal
    from drifting apart into a picker offering something the API rejects.
    """
    if block.origin is not Origin.SYSTEM:
        return list(fields)
    system, _tenant = partition_by_origin(fields)
    return system
