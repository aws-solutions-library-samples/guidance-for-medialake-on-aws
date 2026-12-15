"""Pure helpers: key builders, value conversion, expression building, and the no-scan rule."""

from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path

import pytest
from domain import keys
from infra.table import Expression, from_dynamo, to_dynamo

SRC = Path(__file__).resolve().parents[2] / "src" / "collections"


class TestKeys:
    def test_every_partition_starts_with_the_tenant(self):
        built = [
            keys.collection_pk("t", "c"),
            keys.user_pk("t", "u"),
            keys.type_pk("t", "x"),
            keys.grantee_pk("t", "g"),
            keys.parent_key("t", None),
            keys.parent_key("t", "p"),
            keys.type_list_key("t"),
            keys.owner_key("t", "user", "u"),
            keys.ref_lookup_key("t", "ASSET#a"),
        ]
        assert all(k.startswith("TENANT#t#") for k in built)

    def test_collection_id_round_trip(self):
        assert keys.collection_id_from_pk(keys.collection_pk("t", "abc")) == "abc"
        with pytest.raises(ValueError):
            keys.collection_id_from_pk("TENANT#t#USER#u")

    @pytest.mark.parametrize(
        ("ref_key", "owner"),
        [
            ("ASSET#a1", "ASSET#a1"),
            ("ASEG#a1#T#0000#0005", "ASSET#a1"),
            ("ENTITY#e1", "ENTITY#e1"),
        ],
    )
    def test_owning_ref(self, ref_key, owner):
        assert keys.owning_ref(ref_key) == owner

    @pytest.mark.parametrize("bad", ["", "ASSET", "NOPE#x"])
    def test_owning_ref_rejects_unknown(self, bad):
        with pytest.raises(ValueError):
            keys.owning_ref(bad)

    def test_name_key_is_case_insensitive_and_ends_with_the_id(self):
        assert keys.name_key("Alpha", "c1") == keys.name_key("ALPHA", "c1")
        assert keys.name_key("b", "c1") > keys.name_key("A", "c9")

    def test_root_and_child_partitions_differ(self):
        assert keys.parent_key("t", None) != keys.parent_key("t", "p")

    def test_the_index_attribute_names_match_the_stack_constants(self):
        # The infra constants are the authority on the index key names.
        repo_root = Path(__file__).resolve().parents[3]
        text = (repo_root / "infra" / "constants" / "_services" / "collections.py").read_text()
        for name in (
            keys.PARENT_PK,
            keys.PARENT_SK,
            keys.OWNER_PK,
            keys.GRANTEE_PK,
            keys.REF_PK,
            keys.INDEX_COLLECTION_SK,
        ):
            assert f'"{name}"' in text


class TestConversion:
    def test_floats_become_decimals_and_back(self):
        stored = to_dynamo({"a": 1.5, "b": [2.25, {"c": 3}], "d": None, "e": 7})
        assert stored == {"a": Decimal("1.5"), "b": [Decimal("2.25"), {"c": 3}], "e": 7}
        assert from_dynamo({"a": Decimal("1.5"), "b": [Decimal("3")]}) == {"a": 1.5, "b": [3]}
        assert isinstance(from_dynamo(Decimal("3")), int)


class TestExpression:
    def test_names_and_values_are_placeholders_never_spliced(self):
        expr = Expression()
        expr.set(("grants", "users", "u-1; DROP"), {"level": "viewer"})
        expr.remove("deleted_at")
        params = expr.params("attribute_exists(PK)")
        assert params["UpdateExpression"] == "SET #n0.#n1.#n2 = :v0 REMOVE #n3"
        assert "u-1; DROP" not in params["UpdateExpression"]
        assert params["ExpressionAttributeNames"]["#n2"] == "u-1; DROP"

    def test_a_name_is_reused(self):
        expr = Expression()
        assert expr.name("version") == expr.name("version")


class TestNoScan:
    def test_nothing_in_the_package_scans_or_restarts_a_query_from_the_head(self):
        offenders = []
        for path in SRC.rglob("*.py"):
            if "workers" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Attribute) and node.attr in {"scan", "paginate"}:
                    offenders.append(f"{path.name}:{node.lineno}:{node.attr}")
        assert offenders == []

    def test_every_query_goes_through_the_paging_helper(self):
        calls = []
        for path in SRC.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Attribute) and node.attr == "query":
                    calls.append(path.name)
        assert calls == ["table.py"]
