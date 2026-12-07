"""The two binding-carrier copies are held equal by an AST comparison, not convention.

They cannot share one module: ``search`` and ``config`` are **separate Lambda
domains**. Each function unpacks flat at ``/var/task``, so ``config`` importing
``search``'s ``domain.field_binding`` is an ``ImportError`` at cold start. A single
shared copy would need the module promoted into a shared layer.

So the duplication stays and is **guarded**, the same way
``connectors/domain/hash_outcomes.py`` mirrors ``assets/domain/content_hash.py``. Two
copies kept in step by convention drift; the comment on ``_PROJECTION_FOR_TARGET`` in
``config/api/routes/search_profiles.py`` describes what a stale projection constant
does — the publish gate declares every field unbound and reports it as a
profile-authoring mistake.

The parity is checked by **AST**, not by importing both modules: putting two domains'
``src`` directories on ``sys.path`` in one process makes their flat ``domain``
packages shadow each other.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
_SEARCH_COPY = _BACKEND / "src/search/domain/field_binding.py"
_CONFIG_COPY = _BACKEND / "src/config/domain/search_binding.py"

#: Everything that was deleted. Neither copy may reintroduce any of it: the
#: reconciliation is now solved upstream by the mapping generator, so a gate here
#: could only ever verify a derivation against itself.
_DELETED_BY_6_2 = (
    "validate_binding",
    "validate_projection",
    "BindingError",
    "BindingViolation",
    "DOC_VALUED_TYPES",
    "DOC_VALUED_OPERATIONS",
    "EXACT_VALUED_OPERATIONS",
    "EMPTY_BINDING_SET",
    "_resolve_path",
    "_mapping_leaf",
)

#: The carriers that survive, because per-operation physical fields are exactly what
#: keeps Bug 1c and Bug 1d fixed.
_SURVIVING_CARRIERS = (
    "Operation",
    "FieldBinding",
    "BindingProjection",
    "BindingSet",
)


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _top_level_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in _tree(path).body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def _enum_members(path: Path, class_name: str) -> dict[str, str]:
    for node in _tree(path).body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            members: dict[str, str] = {}
            for statement in node.body:
                if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Constant):
                    for target in statement.targets:
                        if isinstance(target, ast.Name):
                            members[target.id] = statement.value.value
            return members
    raise AssertionError(f"{class_name} not found in {path.name}")


def _method_names(path: Path, class_name: str) -> set[str]:
    for node in _tree(path).body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {
                statement.name for statement in node.body if isinstance(statement, ast.FunctionDef)
            }
    raise AssertionError(f"{class_name} not found in {path.name}")


class TestBothCopiesExist:
    def test_neither_copy_was_deleted(self) -> None:
        """`config` importing `search`'s domain is an ImportError at cold start, not a
        layering opinion — each Lambda unpacks flat at /var/task."""
        assert _SEARCH_COPY.is_file()
        assert _CONFIG_COPY.is_file()

    def test_config_does_not_import_the_search_domain(self) -> None:
        """The thing that makes the duplication necessary, asserted rather than assumed."""
        source = _CONFIG_COPY.read_text(encoding="utf-8")
        assert "from domain.field_binding" not in source
        assert "import field_binding" not in source


@pytest.mark.parametrize("path", [_SEARCH_COPY, _CONFIG_COPY], ids=["search", "config"])
class TestTheReconciliationIsGoneFromBothCopies:
    @pytest.mark.parametrize("name", _DELETED_BY_6_2)
    def test_the_deleted_gate_surface_stays_deleted(self, path: Path, name: str) -> None:
        assert name not in _top_level_names(path), (
            f"{name} reappeared in {path.name}. It was removed: the mapping is "
            "now DERIVED from the declaration, so a gate comparing the two can only "
            "verify a derivation against itself."
        )

    @pytest.mark.parametrize("name", _SURVIVING_CARRIERS)
    def test_the_carriers_survive(self, path: Path, name: str) -> None:
        """Deleting these would take Bug 1c and Bug 1d's fixes with them."""
        assert name in _top_level_names(path)

    def test_the_error_kind_strings_are_gone_too(self, path: Path) -> None:
        """Not just the enum — the literals, since a string reintroduces the kind."""
        source = path.read_text(encoding="utf-8")
        body = source.split('"""', 2)[-1]
        for literal in (
            '"physicalFieldMissing"',
            '"operationIncompatible"',
            '"sourcePathUnresolved"',
        ):
            assert literal not in body, f"{literal} still emitted from {path.name}"


class TestTheTwoCopiesAgree:
    """Where they differ, they differ in a way nothing notices until production."""

    def test_the_top_level_surface_is_identical(self) -> None:
        search = _top_level_names(_SEARCH_COPY)
        config = _top_level_names(_CONFIG_COPY)
        assert search == config, (
            f"search-only={sorted(search - config)} config-only={sorted(config - search)}"
        )

    def test_the_operation_enum_matches_member_for_member_and_value_for_value(self) -> None:
        """A renamed member is as bad as a missing one: `Operation.FACET` resolving to a
        different string in Config than in Search means the publish gate validates an
        operation the query path never builds."""
        assert _enum_members(_SEARCH_COPY, "Operation") == _enum_members(_CONFIG_COPY, "Operation")

    @pytest.mark.parametrize("class_name", ["FieldBinding", "BindingProjection", "BindingSet"])
    def test_each_carriers_methods_match(self, class_name: str) -> None:
        search = _method_names(_SEARCH_COPY, class_name)
        config = _method_names(_CONFIG_COPY, class_name)
        assert search == config, (
            f"{class_name}: search-only={sorted(search - config)} "
            f"config-only={sorted(config - search)}"
        )

    def test_the_unmapped_type_table_matches(self) -> None:
        """A sort against a field absent from a fresh index is a no-op rather than a
        400 *because of this table*; two versions of it means one service's sorts 400."""

        def table(path: Path) -> dict[str, str]:
            for node in _tree(path).body:
                target = None
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    target = node.target.id
                elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                    target = node.targets[0].id
                if target == "_UNMAPPED_FOR_MAPPING_TYPE" and isinstance(node.value, ast.Dict):
                    return {
                        key.value: value.value
                        for key, value in zip(node.value.keys, node.value.values, strict=True)
                        if isinstance(key, ast.Constant) and isinstance(value, ast.Constant)
                    }
            raise AssertionError(f"_UNMAPPED_FOR_MAPPING_TYPE not found in {path.name}")

        assert table(_SEARCH_COPY) == table(_CONFIG_COPY)

    def test_the_field_binding_dataclass_fields_match(self) -> None:
        """A field present in one copy and not the other makes a round-trip lossy in
        one direction only, which reads as data corruption rather than a schema gap."""

        def annotated(path: Path) -> list[str]:
            for node in _tree(path).body:
                if isinstance(node, ast.ClassDef) and node.name == "FieldBinding":
                    return [
                        statement.target.id
                        for statement in node.body
                        if isinstance(statement, ast.AnnAssign)
                        and isinstance(statement.target, ast.Name)
                    ]
            raise AssertionError("FieldBinding not found")

        assert annotated(_SEARCH_COPY) == annotated(_CONFIG_COPY)


class TestTheGuardWouldActuallyFire:
    """A parity test that cannot fail is worse than none — it reads as coverage."""

    def test_the_parser_finds_a_non_trivial_surface(self) -> None:
        names = _top_level_names(_SEARCH_COPY)
        assert len(names) >= 5, f"parser drifted; found only {sorted(names)}"

    def test_the_enum_parser_finds_real_members(self) -> None:
        members = _enum_members(_SEARCH_COPY, "Operation")
        assert len(members) >= 4
        assert members["FACET"] == "facet"

    def test_a_missing_class_is_an_error_not_an_empty_pass(self) -> None:
        with pytest.raises(AssertionError, match="not found"):
            _method_names(_SEARCH_COPY, "NoSuchCarrier")
