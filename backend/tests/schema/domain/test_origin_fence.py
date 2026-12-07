"""A system block may not include a tenant-origin field.

The AC's wording carries the whole design: enforced **at authoring on `Field.origin`**, *not by
partition inference* and *not by convention*. Each of those three clauses
rules out a specific wrong implementation, and the tests are organised around them.

**Not the partition.** Inferring ownership from where a row is stored breaks for the
portable ids the design introduces — the point of a portable id is that the same field can be
referenced from elsewhere — and it silently answers "system" for whichever partition the
caller chose. So the fence reads the attribute, and a field whose attribute and partition
would disagree is still judged on the attribute.

**Not convention.** The field picker hides tenant fields from system-block pickers, client-side.
The plan's risk table is explicit that a picker which merely hides them "still lets a
crafted request reference one" and the answer is "**both, not either**". So the server
refusal and the client's offer are the same rule read in two directions — which is why
`visible_fields_for_block` is tested against `assert_block_fields_respect_origin` rather
than on its own.

**The fence runs ONE way, and that asymmetry is deliberate.** A *tenant* block may
reference a *system* field freely: that is what the canonical registry is for, and it
is what makes a query written against `technical.audio.sampleRate` portable. The harm runs
one way — a system block is mounted by every profile that carries it, so a tenant field
inside one appears in every tenant's compiled artifact and its *name* leaks.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest
from domain import origin_fence
from domain.errors import TenantFieldInSystemBlockError, TenantMayNotMutateSystemRecordError
from domain.origin_fence import (
    assert_block_fields_respect_origin,
    assert_reference_is_permitted,
    assert_tenant_may_mutate,
    owning_tenant_for,
    partition_by_origin,
    visible_fields_for_block,
)
from domain.records import Block, Field
from domain.vocabulary import Origin, Plane


def _system_block(namespace: str = "technical.audio") -> Block:
    return Block(
        block_id="blk-11111111-1111-4111-8111-111111111111",
        namespace=namespace,
        plane=Plane.ASSET,
        origin=Origin.SYSTEM,
    )


def _tenant_block(namespace: str = "acme.editorial") -> Block:
    return Block(
        block_id="blk-22222222-2222-4222-8222-222222222222",
        namespace=namespace,
        plane=Plane.ASSET,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
    )


def _system_field(field_id: str = "fld-33333333-3333-4333-8333-333333333333") -> Field:
    return Field(field_id=field_id, type="string", origin=Origin.SYSTEM)


def _tenant_field(
    field_id: str = "fld-44444444-4444-4444-8444-444444444444",
    owner: str = "t-acme",
) -> Field:
    return Field(field_id=field_id, type="string", origin=Origin.TENANT, owner_tenant_id=owner)


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


class TestASystemBlockRefusesATenantField:
    def test_a_single_tenant_field_is_refused(self):
        with pytest.raises(TenantFieldInSystemBlockError) as excinfo:
            assert_block_fields_respect_origin(_system_block(), [_tenant_field()])
        assert excinfo.value.error_code == "SCHEMA-062"

    def test_it_is_refused_even_beside_valid_system_fields(self):
        """The realistic shape: one tenant field slipped into an otherwise correct block.
        A check that only looked at the first field, or bailed on the first system field it
        saw, would pass this."""
        with pytest.raises(TenantFieldInSystemBlockError):
            assert_block_fields_respect_origin(
                _system_block(),
                [_system_field("fld-a1111111-1111-4111-8111-111111111111"), _tenant_field()],
            )

    def test_the_message_names_every_offender_not_just_the_first(self):
        """An author fixing one field at a time, re-submitting, and being told about the
        next one is a worse experience than being told all three — and it is also slower to
        diagnose, because each round looks like a new problem."""
        offenders = [
            _tenant_field("fld-b1111111-1111-4111-8111-111111111111", "t-acme"),
            _tenant_field("fld-b2222222-2222-4222-8222-222222222222", "t-acme"),
            _tenant_field("fld-b3333333-3333-4333-8333-333333333333", "t-other"),
        ]
        with pytest.raises(TenantFieldInSystemBlockError) as excinfo:
            assert_block_fields_respect_origin(_system_block(), offenders)
        message = str(excinfo.value)
        for field in offenders:
            assert field.field_id in message
        assert "3 tenant-origin field" in message

    def test_the_message_points_at_the_extension_slot(self):
        """The remedy, named. This is why the error has its own code: "invalid field" sends
        an author looking for a malformed definition, when the definition is fine and only
        its placement is wrong."""
        with pytest.raises(TenantFieldInSystemBlockError) as excinfo:
            assert_block_fields_respect_origin(_system_block(), [_tenant_field()])
        message = str(excinfo.value)
        assert "extension slot" in message
        assert "'ext'" in message, "the block's actual slot name should be quoted"

    def test_the_message_names_the_owning_tenant(self):
        """Which tenant's field leaked is the first thing an operator needs, and it is not
        recoverable from the field id — that is the whole point of opaque ids."""
        with pytest.raises(TenantFieldInSystemBlockError) as excinfo:
            assert_block_fields_respect_origin(
                _system_block(), [_tenant_field(owner="t-someone-else")]
            )
        assert "t-someone-else" in str(excinfo.value)

    def test_a_system_block_of_only_system_fields_passes(self):
        assert_block_fields_respect_origin(
            _system_block(),
            [
                _system_field("fld-c1111111-1111-4111-8111-111111111111"),
                _system_field("fld-c2222222-2222-4222-8222-222222222222"),
            ],
        )

    def test_an_empty_field_list_passes(self):
        """A block mid-authoring has no fields yet. Refusing here would make the fence a
        completeness check, which it is not — and would block the first save."""
        assert_block_fields_respect_origin(_system_block(), [])


class TestTheFenceRunsOneWayOnPurpose:
    def test_a_tenant_block_may_reference_a_system_field(self):
        """Referencing a canonical system field is exactly what the registry exists for, and it is what
        makes a query written against a system path portable. A
        symmetric fence would forbid the registry's main use."""
        assert_block_fields_respect_origin(_tenant_block(), [_system_field()])

    def test_a_tenant_block_may_mix_both_origins(self):
        assert_block_fields_respect_origin(_tenant_block(), [_system_field(), _tenant_field()])

    def test_a_tenant_block_may_reference_another_tenants_field_here(self):
        """Deliberately NOT this module's business. Cross-tenant *tenant-to-tenant*
        referencing is an access-control question answered on the read path by the tenant
        partition, and duplicating it here would put one rule in two places that could
        disagree. This fence answers exactly one question: system blocks."""
        assert_block_fields_respect_origin(_tenant_block(), [_tenant_field(owner="t-other")])


class TestTheDecisionReadsTheAttributeNotThePartition:
    def test_the_check_never_consults_an_owner_partition(self):
        """The fence must decide on `origin`, never on a partition, table or storage key.

        Asserted on the ATTRIBUTES the module actually reads, collected from the AST. Two
        weaker forms were tried and both were wrong: a substring scan of the source flagged
        the module's own prose explaining why the partition is the wrong source, and then
        flagged `partition_by_origin` — whose name means "split a list", nothing to do with
        storage. Enumerating the reads is the check that says what it means.

        This matters because a partition-derived implementation would agree with the
        attribute in every fixture in this file. The two diverge only for the portable ids
        the design introduces, which is the case no unit fixture naturally builds — so the
        structure has to be asserted rather than the behaviour.
        """
        import ast

        tree = ast.parse(inspect.getsource(origin_fence))
        reads = {
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
        }

        #: Everything the fence is allowed to look at on a record. `owner_tenant_id` is read
        #: for the error MESSAGE only — naming the tenant whose field leaked — never to
        #: decide. `append`/`join` are list and string builtins, not record reads.
        permitted = {
            "origin",
            "owner_tenant_id",
            "field_id",
            "namespace",
            "extension_slot",
            "SYSTEM",
            "TENANT",
            "append",
            "join",
        }
        assert reads <= permitted, (
            f"origin_fence reads {sorted(reads - permitted)}; ownership is an ATTRIBUTE "
            "and inferring it from storage breaks for the portable ids the design introduces"
        )

        # And no subscripting at all — a `record["pk"]` style read is the shape a
        # partition-derived check takes when it is not an attribute access.
        assert not [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant)
        ], (
            "origin_fence subscripts a constant key; the fence reads typed records, not "
            "raw storage items"
        )

        assert "origin is Origin.SYSTEM" in ast.unparse(tree)

    def test_origin_is_a_required_attribute_of_a_tenant_field(self):
        """The premise. If `Field` allowed `origin=tenant` with no owner, the fence would
        still refuse the field but could not say whose it was — and the origin fence's enforcement
        keys on exactly this value."""
        from domain.errors import SchemaValidationError

        with pytest.raises(SchemaValidationError):
            Field(
                field_id="fld-d1111111-1111-4111-8111-111111111111",
                type="string",
                origin=Origin.TENANT,
            )

    def test_a_system_field_may_not_carry_an_owner(self):
        from domain.errors import SchemaValidationError

        with pytest.raises(SchemaValidationError):
            Field(
                field_id="fld-d2222222-2222-4222-8222-222222222222",
                type="string",
                origin=Origin.SYSTEM,
                owner_tenant_id="t-acme",
            )


class TestPartitionByOriginReportsBothSides:
    def test_both_lists_come_back(self):
        """Two lists rather than a filter, so a caller can report both. "These three are
        tenant-owned" is a message; "one of your fields is invalid" is not."""
        system = [_system_field("fld-e1111111-1111-4111-8111-111111111111")]
        tenant = [_tenant_field("fld-e2222222-2222-4222-8222-222222222222")]
        got_system, got_tenant = partition_by_origin([*system, *tenant])
        assert [f.field_id for f in got_system] == [f.field_id for f in system]
        assert [f.field_id for f in got_tenant] == [f.field_id for f in tenant]

    def test_order_is_preserved_within_each_side(self):
        """An author's field order is the JSON property order and the display order; a
        message that reordered them would be harder to match against the submission."""
        ids = [
            "fld-f1111111-1111-4111-8111-111111111111",
            "fld-f2222222-2222-4222-8222-222222222222",
            "fld-f3333333-3333-4333-8333-333333333333",
        ]
        _system, tenant = partition_by_origin([_tenant_field(i) for i in ids])
        assert [f.field_id for f in tenant] == ids

    def test_an_empty_input_gives_two_empty_lists(self):
        assert partition_by_origin([]) == ([], [])


# ---------------------------------------------------------------------------
# The server half — the picker's offer is the fence read forwards
# ---------------------------------------------------------------------------


class TestTheVisibleSetIsTheSameRuleReadForwards:
    def test_a_system_block_offers_only_system_fields(self):
        """**Excluded entirely, not returned-and-flagged.** A shown-and-disabled entry still
        discloses the tenant field's name, and the name is what the fence protects: it is the
        JSON property, the mapping path and the mention alias."""
        visible = visible_fields_for_block(_system_block(), [_system_field(), _tenant_field()])
        assert [f.origin for f in visible] == [Origin.SYSTEM]

    def test_a_tenant_block_offers_everything_it_may_reference(self):
        visible = visible_fields_for_block(_tenant_block(), [_system_field(), _tenant_field()])
        assert len(visible) == 2

    @pytest.mark.parametrize("block_factory", [_system_block, _tenant_block])
    def test_everything_offered_is_accepted_and_nothing_accepted_is_hidden(self, block_factory):
        """The property that matters, stated as a round trip rather than as two lists.

        A picker offering a field the API then rejects is the drift 11.7's "both, not
        either" warns about; a field the API accepts but the picker hides is a capability
        nobody can reach. Asserting both directions is what keeps the two halves one rule.
        """
        block = block_factory()
        candidates = [
            _system_field("fld-a1111111-1111-4111-8111-111111111111"),
            _tenant_field("fld-a2222222-2222-4222-8222-222222222222"),
            _system_field("fld-a3333333-3333-4333-8333-333333333333"),
        ]
        visible = visible_fields_for_block(block, candidates)

        # Forwards: everything offered is accepted, individually and together.
        for field in visible:
            assert_reference_is_permitted(block, field)
        assert_block_fields_respect_origin(block, visible)

        # Backwards: everything hidden really would have been refused.
        for field in [f for f in candidates if f not in visible]:
            with pytest.raises(TenantFieldInSystemBlockError):
                assert_reference_is_permitted(block, field)

    def test_the_single_field_form_delegates_to_the_batch_rule(self):
        """Two entry points because they run at different moments — adding a reference is
        when an author can still be told which field is wrong, publish is when the block is
        otherwise complete. One rule underneath, so they cannot disagree."""
        source = inspect.getsource(origin_fence.assert_reference_is_permitted)
        assert "assert_block_fields_respect_origin(block, [field])" in source


class TestTheModuleRefusesToGuessFromIds:
    def test_the_public_functions_take_resolved_fields(self):
        """Every entry point takes `Field` records, never id strings. A caller holding only
        `BlockFieldReference` objects cannot answer the origin question — the reference
        carries an id and a name and nothing else — so making it resolve first is the
        design, not an inconvenience."""
        for name in (
            "assert_block_fields_respect_origin",
            "assert_reference_is_permitted",
            "visible_fields_for_block",
            "partition_by_origin",
        ):
            signature = inspect.signature(getattr(origin_fence, name))
            annotations = [str(p.annotation) for p in signature.parameters.values()]
            assert any("Field" in a for a in annotations), f"{name}: {annotations}"
            assert not any("str" in a and "Field" not in a for a in annotations), (
                f"{name} accepts a bare string; an id cannot answer the origin question"
            )


#: Codes bound to more than one error class in shipped code. **Not** approval — a ceiling.
#:
#: Empty. ``SCHEMA-022`` was the last entry (``UnresolvableCompositionError`` and
#: ``IncompatibleCompositionError``); both classes were retired with the legacy schema
#: model, as ``SCHEMA-014``'s pair was before them.
#: Both codes stay retired rather than reused; see the note in ``domain/errors.py``.
_KNOWN_CODE_COLLISIONS: dict[str, tuple[str, ...]] = {}


def test_the_error_code_is_not_a_collision():
    """The error-code numbering trap, applied to the code this story mints.

    ``SCHEMA-041`` reads like the natural choice and is already
    ``FieldSemanticsImmutableError``. Reusing it would give one code two meanings in one
    service — the exact defect the V2 block's numbering note exists to prevent, and the
    reason ``SCHEMA-031`` was not reused for the If-Match pair either.

    What is asserted is **one code, one meaning**, not one code one call site. Several codes
    are legitimately raised from many places: ``SCHEMA-026`` is emitted from twenty-odd
    sites across ``namespace.py`` and the namespaces route, all of them the same
    namespace-validation failure. That is a shared code, not a collision. A collision is one
    number bound to two different error *classes* — which this found two of, both
    pre-existing and both recorded above.
    """
    import re

    src = Path(__file__).resolve().parents[3] / "src" / "schema"
    errors = (src / "domain" / "errors.py").read_text(encoding="utf-8")

    declared = re.findall(
        r'class (\w+)\((?:[\w.]+)\):(?:.|\n)*?error_code[=\s]*[:=]\s*"(SCHEMA-\d{3})"',
        errors,
    )
    by_code: dict[str, list[str]] = {}
    for cls, code in declared:
        by_code.setdefault(code, []).append(cls)

    collisions = {code: tuple(names) for code, names in by_code.items() if len(names) > 1}
    assert collisions == _KNOWN_CODE_COLLISIONS, (
        "the set of codes bound to two error classes changed.\n"
        f"  now:   {collisions}\n"
        f"  known: {_KNOWN_CODE_COLLISIONS}\n"
        "A NEW collision must be fixed, not added here. A collision that has been RESOLVED "
        "should be removed from the known list, so the ceiling shrinks and never grows."
    )

    assert by_code.get("SCHEMA-062") == ["TenantFieldInSystemBlockError"], (
        f"SCHEMA-062 is bound to {by_code.get('SCHEMA-062')}; the fence's code must be "
        "registered in the catalog and belong to it alone"
    )
    assert "SCHEMA-041" in by_code, "the code that reads like the natural choice is taken"
    assert by_code["SCHEMA-041"] != ["TenantFieldInSystemBlockError"]


# ---------------------------------------------------------------------------
# The catalog fence — making system records readable made them writable
# ---------------------------------------------------------------------------


class TestATenantMayNotMutateASystemRecord:
    """The V2 catalog is seeded once into ``TENANT#SYSTEM`` and merged into every tenant's view.

    Before that merge a system id simply was not visible to a tenant, so every mutation route
    answered ``404`` and was fenced BY ACCIDENT. The merge removed the accident. Without this
    check a tenant's edit lands a row in its own partition that shadows the platform record for
    that tenant alone — so one tenant silently sees a different definition of a shared block, and
    the platform loses the guarantee that makes adding a field to a system block safe.
    """

    def test_a_system_record_is_refused(self):
        record = SimpleNamespace(origin=Origin.SYSTEM)
        with pytest.raises(TenantMayNotMutateSystemRecordError) as exc:
            assert_tenant_may_mutate(record, record_kind="block", record_id="blk-1")
        assert exc.value.error_code == "SCHEMA-007"
        assert exc.value.status_code == 403

    def test_the_refusal_names_the_record_and_the_way_forward(self):
        """ "Forbidden" alone leaves an author with no next action. The message names the id and
        the two supported routes: mount it, or extend it through its declared slot."""
        with pytest.raises(TenantMayNotMutateSystemRecordError) as exc:
            assert_tenant_may_mutate(
                SimpleNamespace(origin=Origin.SYSTEM), record_kind="profile", record_id="prf-9"
            )
        message = str(exc.value)
        assert "prf-9" in message
        assert "mount" in message

    def test_a_tenant_record_passes(self):
        assert_tenant_may_mutate(
            SimpleNamespace(origin=Origin.TENANT), record_kind="field", record_id="fld-1"
        )

    def test_platform_authority_passes_through(self):
        """The platform authors this catalog and edits it on the same routes tenants read it
        through. The fence is about tenants, not about the record being frozen."""
        assert_tenant_may_mutate(
            SimpleNamespace(origin=Origin.SYSTEM),
            record_kind="block",
            record_id="blk-1",
            has_platform_authority=True,
        )

    def test_authority_defaults_to_absent(self):
        """A call site that forgets the argument must refuse, not permit."""
        with pytest.raises(TenantMayNotMutateSystemRecordError):
            assert_tenant_may_mutate(
                SimpleNamespace(origin=Origin.SYSTEM), record_kind="block", record_id="blk-1"
            )

    def test_a_record_without_an_origin_is_permitted(self):
        """The fence refuses only what it can positively identify as system-defined, so a new
        record type cannot be locked out of every mutation by omission."""
        assert_tenant_may_mutate(SimpleNamespace(), record_kind="thing", record_id="x-1")

    def test_it_is_a_403_and_not_a_404(self):
        """The record exists and the caller may read it. Answering 404 would send an author
        hunting a missing id instead of telling them the catalog is platform-owned."""
        with pytest.raises(TenantMayNotMutateSystemRecordError) as exc:
            assert_tenant_may_mutate(
                SimpleNamespace(origin=Origin.SYSTEM), record_kind="block", record_id="blk-1"
            )
        assert exc.value.status_code == 403


class TestAnEditLandsInTheRecordsOwnPartition:
    """The write-side counterpart of the fence, and the more damaging of the two gaps.

    A platform admin renamed the seeded ``video`` profile on a fresh deployment. The fence
    correctly permitted it — the platform owns the catalog — and the row landed under
    ``TENANT#default`` instead of the system partition. The response was ``200`` and the profile
    came back with **no mounts at all**: nothing was lost, the nine mount rows were still in the
    system partition, but ``get_profile`` reads mounts from the partition the profile row came
    from, which is the correct rule and is exactly what made the shadow empty. One edit reduced a
    nine-mount profile to one that composes to nothing, for one tenant, silently.
    """

    def test_a_system_record_is_written_to_the_system_partition(self):
        assert (
            owning_tenant_for(
                SimpleNamespace(origin=Origin.SYSTEM),
                caller_tenant_id="default",
                system_tenant_id="SYSTEM",
            )
            == "SYSTEM"
        )

    def test_a_tenant_record_is_written_to_the_callers_partition(self):
        assert (
            owning_tenant_for(
                SimpleNamespace(origin=Origin.TENANT),
                caller_tenant_id="t-acme",
                system_tenant_id="SYSTEM",
            )
            == "t-acme"
        )

    def test_a_record_without_an_origin_stays_with_the_caller(self):
        """Same posture as the fence: only a positively-identified system record is redirected,
        so a new record type is not silently written into the shared partition."""
        assert (
            owning_tenant_for(
                SimpleNamespace(), caller_tenant_id="t-acme", system_tenant_id="SYSTEM"
            )
            == "t-acme"
        )

    def test_the_sentinel_is_passed_in_rather_than_imported(self):
        """So the domain stays free of infrastructure constants — asserted by using a different
        sentinel than the real one and getting it back."""
        assert (
            owning_tenant_for(
                SimpleNamespace(origin=Origin.SYSTEM),
                caller_tenant_id="t-acme",
                system_tenant_id="A-DIFFERENT-SENTINEL",
            )
            == "A-DIFFERENT-SENTINEL"
        )
