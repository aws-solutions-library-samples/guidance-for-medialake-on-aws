"""A namespace's next metadata version follows its stored versions, never just the alias.

A minted flat key (``POST /entities`` writes ``VERSION#1`` and an alias with
``latest: 1``) is mirrored by every production system write to the entity's own type
namespace. The mirror used to rewrite that alias as a non-versioned value with no
``latest`` while ``VERSION#1`` stayed, so a later user edit of the key planned
``VERSION#1`` again, lost the ``attribute_not_exists`` race on every retry and surfaced
an untyped ``ConditionFailed: version:description`` as a 502 (a test deployment). Runs against
the real repository transaction (moto) so the conditions are the ones DynamoDB checks.
"""

from __future__ import annotations

import pytest

from tests._support.activity import make_test_ctx
from tests.entities.domain.metadata_fakes import AcceptingValidator
from tests.entities.workers import conftest as _workers
from tests.entities.workers.conftest import T, make_entity

#: The two-table moto repository fixture the worker tests use.
moto_repo = _workers.moto_repo


class _Direct:
    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": "direct", "versioning_enabled": True}


def _minted_interview(repo) -> None:
    make_entity(
        repo,
        "e1",
        entity_type_id="interview",
        metadata={"description": "First window description", "analysisStatus": "live"},
    )


def _pipeline_close(repo) -> None:
    from domain.metadata_service import record_system_namespace_write  # noqa: PLC0415

    record_system_namespace_write(
        repo,
        tenant_id=T,
        entity_id="e1",
        namespace="entity.interview",
        value={"description": "Final description", "analysisStatus": "final"},
        principal="run-1",
        ctx=make_test_ctx(),
        write_mode_resolver=_Direct(),
        validator=AcceptingValidator(),
    )


def _user_edit(repo, value: str):
    from domain.metadata_service import apply_metadata_patch  # noqa: PLC0415

    return apply_metadata_patch(
        repo,
        tenant_id=T,
        entity_id="e1",
        patch={"description": value},
        user_id="u1",
        write_mode_resolver=_Direct(),
        validator=AcceptingValidator(),
        ctx=make_test_ctx(),
    )


def _versions(repo, namespace: str) -> list[int]:
    return [int(r["meta_version"]) for r in repo.list_meta_versions(T, "e1", namespace)]


def test_the_flat_key_mirror_appends_a_version_instead_of_dropping_the_pointers(moto_repo):
    _minted_interview(moto_repo)
    _pipeline_close(moto_repo)

    alias = moto_repo.get_meta_alias(T, "e1", "description")
    assert alias["production_value"] == "Final description"
    assert int(alias["latest"]) == 2
    assert int(alias["production"]) == 2
    assert _versions(moto_repo, "description") == [1, 2]


def test_a_user_edit_after_a_pipeline_write_lands_as_the_next_version(moto_repo):
    _minted_interview(moto_repo)
    _pipeline_close(moto_repo)

    result = _user_edit(moto_repo, "Edited by a person")

    assert result.ok
    assert result.created_versions == {"description": 3}
    alias = moto_repo.get_meta_alias(T, "e1", "description")
    assert alias["production_value"] == "Edited by a person"
    assert int(alias["production"]) == 3
    assert _versions(moto_repo, "description") == [1, 2, 3]


def _strip_pointers(repo) -> None:
    """Rewrite the ``description`` alias the way the old mirror left it: a plain
    value with no ``production``/``latest`` while ``VERSION#1`` is still stored."""
    from domain.metadata_write import ANY_ALIAS, MetadataWrite  # noqa: PLC0415

    repo.write_metadata(
        T,
        "e1",
        [
            MetadataWrite(
                namespace="description",
                alias={
                    "namespace": "description",
                    "versioned": False,
                    "production_value": "An earlier pipeline description",
                },
                expected_latest=ANY_ALIAS,
            )
        ],
        ctx=make_test_ctx(),
    )


def test_an_alias_already_stripped_of_its_pointers_writes_above_its_stored_versions(moto_repo):
    """Entities the old mirror already rewrote: the alias has no ``latest`` but
    ``VERSION#1`` exists. The edit writes ``VERSION#2`` instead of colliding."""
    _minted_interview(moto_repo)
    _strip_pointers(moto_repo)

    result = _user_edit(moto_repo, "Edited by a person")

    assert result.ok
    assert result.created_versions == {"description": 2}
    alias = moto_repo.get_meta_alias(T, "e1", "description")
    assert alias["production_value"] == "Edited by a person"
    assert int(alias["latest"]) == 2
    assert "versioned" not in alias
    assert _versions(moto_repo, "description") == [1, 2]


def test_a_stripped_alias_is_healed_by_the_next_pipeline_write(moto_repo):
    _minted_interview(moto_repo)
    _strip_pointers(moto_repo)

    _pipeline_close(moto_repo)

    alias = moto_repo.get_meta_alias(T, "e1", "description")
    assert int(alias["latest"]) == 2
    assert int(alias["production"]) == 2
    assert _versions(moto_repo, "description") == [1, 2]


def test_a_stripped_alias_can_still_be_rolled_back_to_its_stored_version(moto_repo):
    from domain.metadata_service import repoint_production  # noqa: PLC0415

    _minted_interview(moto_repo)
    _strip_pointers(moto_repo)

    result = repoint_production(
        moto_repo,
        tenant_id=T,
        entity_id="e1",
        namespace="description",
        n=1,
        user_id="u1",
        action="rollback",
        ctx=make_test_ctx(),
    )

    assert result["to_version"] == 1
    alias = moto_repo.get_meta_alias(T, "e1", "description")
    assert alias["production_value"] == "First window description"
    assert int(alias["production"]) == 1


def test_a_write_that_keeps_losing_the_race_is_a_typed_conflict(moto_repo):
    from domain.write_errors import VERSION_CONFLICT, ConditionFailed, EntityWriteError

    _minted_interview(moto_repo)

    def always_moved(*_args, **_kwargs):
        raise ConditionFailed("version:description")

    moto_repo.write_metadata = always_moved
    with pytest.raises(EntityWriteError) as caught:
        _user_edit(moto_repo, "Edited by a person")
    assert caught.value.code == VERSION_CONFLICT
    assert caught.value.status_code == 409
