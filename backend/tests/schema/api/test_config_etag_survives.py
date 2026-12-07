"""Two things the block-config routes deliberately keep, each a test rather than a paragraph.

* Block config keeps **ETag optimistic concurrency**. Losing it is silent: two admins editing
  a promotion policy both get ``200`` and the second overwrites the first.
* Output contracts sit **outside** the grant vocabulary. An ``is_output_contract`` block
  mints no namespace record, stores nothing and is sealed against extension, so nothing in
  the grant model refers to it. Stated so its absence does not read as an oversight.

The ``If-Match`` mechanics themselves (428 versus 412, header casing, list and weak forms)
are pinned in ``test_preconditions.py``; this file pins that the config routes use them.
"""

from __future__ import annotations

import inspect
from decimal import Decimal
from pathlib import Path

import pytest
from api import preconditions
from api.routes import blocks
from domain.errors import PreconditionRequiredError, StalePreconditionError
from domain.granularity_policy import GranularityPolicyInvalid
from domain.records import BlockConfig

from permissions import ROUTE_PERMISSIONS

_ROUTES = Path(__file__).resolve().parents[3] / "src/schema/api/routes"


class TestTheBlockConfigRoutesUseTheSharedPreconditions:
    def test_there_is_no_second_etag_module(self) -> None:
        """A per-module copy is how one route starts answering 412 where another answers 428."""
        assert not (_ROUTES / "namespaces.py").exists()

    def test_the_block_routes_use_the_shared_helpers(self) -> None:
        """Compared by defining file: the routes import ``preconditions`` flat, as the Lambda
        does, so the test session holds it under two module names."""
        shared = inspect.getfile(preconditions)
        assert inspect.getfile(blocks.compute_etag) == shared
        assert inspect.getfile(blocks.assert_if_match) == shared

    def test_a_missing_precondition_is_428_and_a_stale_one_412(self) -> None:
        etag = preconditions.compute_etag(blocks._serialize_config(BlockConfig()))
        with pytest.raises(PreconditionRequiredError) as missing:
            preconditions.assert_if_match({}, etag)
        with pytest.raises(StalePreconditionError) as stale:
            preconditions.assert_if_match({"If-Match": '"stale"'}, etag)
        assert (missing.value.status_code, missing.value.error_code) == (428, "SCHEMA-061")
        assert (stale.value.status_code, stale.value.error_code) == (412, "SCHEMA-060")

    def test_the_etag_ignores_decimal_versus_int_and_key_order(self) -> None:
        """A record re-read from DynamoDB holds Decimals; its ETag must match the fresh one."""
        assert preconditions.compute_etag(
            {"a": Decimal("1"), "b": 2}
        ) == preconditions.compute_etag({"b": 2, "a": 1})

    def test_the_granularity_policy_is_not_part_of_the_config_etag(self) -> None:
        """Folding it in would change the token on every publish and invalidate in-flight
        PATCHes for a field the PATCH cannot edit."""
        serialized = blocks._serialize_config(BlockConfig())
        assert not any("granular" in key.lower() for key in serialized)

    def test_the_config_patch_route_is_still_mapped(self) -> None:
        assert ROUTE_PERMISSIONS["PATCH /v1/schemas/blocks/{blockId}/config"] == "schemas:update"

    def test_schema_031_still_belongs_to_the_granularity_policy(self) -> None:
        """The If-Match pair was renumbered to 060/061 because 031 was already taken."""
        assert GranularityPolicyInvalid("x").error_code == "SCHEMA-031"


class TestOutputContractsAreOutsideTheGrantVocabulary:
    def test_no_grant_action_or_scope_refers_to_output_contracts(self) -> None:
        """An ``is_output_contract`` block stores nothing and is sealed, so a grant over it
        would authorise access to something with no stored values."""
        from shared_utilities.metadata_grants import METADATA_ACTIONS, METADATA_SCOPES

        vocabulary = {v.lower() for v in METADATA_ACTIONS | METADATA_SCOPES}
        for token in ("output", "contract", "output_contract", "outputcontract"):
            assert token not in vocabulary

    def test_the_metadata_scopes_are_the_planes_that_host_grants(self) -> None:
        """There is no ``segment`` scope: segment metadata is authorised on the **asset**
        scope, because a segment belongs to an asset. A ``segment`` scope no route passes would
        make every grant narrowed to it deny while reading as a working grant."""
        from shared_utilities.metadata_grants import METADATA_SCOPES

        assert {"asset", "entity", "relationship", "collection"} == METADATA_SCOPES
