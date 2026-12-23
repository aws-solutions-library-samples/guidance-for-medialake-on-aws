"""``EntityRepository.metadata_many``: a page's metadata from the alias rows."""

from __future__ import annotations

from decimal import Decimal

from tests._support.activity import make_test_ctx
from tests.entities.workers import conftest as _workers
from tests.entities.workers.conftest import T, make_entity

#: The two-table moto repository fixture the worker tests use.
moto_repo = _workers.moto_repo


def _write(repo, entity_id, namespace, value):
    from domain.metadata_write import MetadataWrite  # noqa: PLC0415

    repo.write_metadata(
        T,
        entity_id,
        [
            MetadataWrite(
                namespace=namespace,
                version=1,
                record={"value": value},
                alias={"namespace": namespace, "production": 1, "production_value": value},
            )
        ],
        ctx=make_test_ctx(),
    )


def test_each_entity_gets_its_namespaces(moto_repo):
    make_entity(moto_repo, "e1")
    make_entity(moto_repo, "e2")
    _write(moto_repo, "e1", "loc", {"country": "France", "lat": Decimal("48.85")})
    assert moto_repo.assemble_metadata(T, "e1")  # the write landed
    out = moto_repo.metadata_many(T, ["e1", "e2", "e1", ""])
    assert out["e1"] == {"loc": {"country": "France", "lat": Decimal("48.85")}}
    assert out["e2"] == {}


def test_no_ids_reads_nothing(moto_repo):
    assert moto_repo.metadata_many(T, []) == {}
