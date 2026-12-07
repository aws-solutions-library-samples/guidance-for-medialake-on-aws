"""Guardrail: every column the UI offers to sort by is a field the API can sort by.

The data grid derives sortability from `meta.sortField` — a column is sortable iff it
declares one, and the same value is sent as the `sort_by` query param. The API clamps
`sort_by` to an allowlist and FALLS BACK rather than 400ing, which is right for
robustness and wrong for discovering a mistake: a column naming a field the allowlist
does not contain shows an active sort indicator over rows ordered by something else. It
looks like it worked.

That failure has already happened in this codebase in the other direction — `end_time`
sat in the API allowlist while the UI could not reach it, because sortability lived in a
lookup map that had drifted from the columns. The map is gone, but the cross-language
half of the contract was still only a comment ("every `sortField` must appear in
`_VALID_EXECUTION_SORT_FIELDS`"), which nothing enforced.

Deliberately STATIC — `ast` for the Python, `re` for the TypeScript, no imports. The
runtime allowlists live in `infra.search_client`, which imports `opensearchpy`; that is
present for the pipelines domain suite but not for this one, and a build-gating contract
should not be able to fail for want of a runtime dependency. Both sides are parsed from
source, and both parses assert they found something, because a regex that quietly stops
matching is how a static guardrail turns into a test that always passes.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SEARCH_CLIENT = _REPO_ROOT / "backend/src/pipelines/infra/search_client.py"
_EXECUTION_COLUMNS = _REPO_ROOT / "frontend/src/features/pipelines/components/execution-columns.tsx"
_PIPELINE_COLUMNS = _REPO_ROOT / "frontend/src/features/pipelines/components/pipeline-columns.tsx"
_PIPELINE_LIST_CONFIG = (
    _REPO_ROOT / "frontend/src/features/pipelines/components/pipelineListConfig.ts"
)

#: `sortField: 'x'` as written in a column's `meta`.
_SORT_FIELD_LITERAL = re.compile(r"sortField:\s*'([^']+)'")

#: A `key: 'value'` pair inside the shared PIPELINE_SORT_FIELDS map.
_SORT_FIELD_MAP_ENTRY = re.compile(r"\w+:\s*'([^']+)'")


def _dict_keys(source: str, name: str) -> set[str]:
    """String keys of a module-level dict literal, read without importing it."""
    tree = ast.parse(source)
    for node in tree.body:
        targets = (
            [node.target]
            if isinstance(node, ast.AnnAssign)
            else node.targets
            if isinstance(node, ast.Assign)
            else []
        )
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                assert isinstance(node.value, ast.Dict), f"{name} is not a dict literal"
                return {
                    key.value
                    for key in node.value.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                }
    raise AssertionError(f"{name} not found in {_SEARCH_CLIENT}")


def _string_constant(source: str, name: str) -> str:
    """Value of a module-level `NAME = "literal"` assignment."""
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == name
                    and isinstance(node.value, ast.Constant)
                ):
                    return str(node.value.value)
    raise AssertionError(f"{name} not found in {_SEARCH_CLIENT}")


def _allowlist(spec_name: str, unique_field_name: str) -> set[str]:
    """A caller-facing sort allowlist, mirroring how the module derives it.

    The index's unique key is subtracted, exactly as `_VALID_*_SORT_FIELDS` do: it is in
    the spec so it can be appended as the final cursor-stabilising sort clause, NOT so a
    client can ask for it. A column offering to sort by `execution_id` must fail here.
    """
    source = _SEARCH_CLIENT.read_text()
    return _dict_keys(source, spec_name) - {_string_constant(source, unique_field_name)}


def _declared_sort_fields(path: Path) -> set[str]:
    return set(_SORT_FIELD_LITERAL.findall(path.read_text()))


def _pipeline_sort_field_map() -> set[str]:
    """Values of PIPELINE_SORT_FIELDS, the shared map the pipelines list sorts through."""
    source = _PIPELINE_LIST_CONFIG.read_text()
    start = source.index("PIPELINE_SORT_FIELDS = {")
    end = source.index("} as const;", start)
    return set(_SORT_FIELD_MAP_ENTRY.findall(source[start:end]))


class TestExecutionColumnsSortFields:
    def test_every_execution_column_sorts_by_an_allowlisted_field(self):
        declared = _declared_sort_fields(_EXECUTION_COLUMNS)
        allowed = _allowlist("_EXECUTION_SORT_SPEC", "_EXECUTION_UNIQUE_FIELD")

        assert declared, "found no sortField declarations — the regex has gone stale"
        assert declared <= allowed, (
            f"execution columns declare sort fields the API cannot sort by: "
            f"{sorted(declared - allowed)}. The API clamps `sort_by` and falls back to "
            f"`start_time desc`, so the column would show an active sort indicator over "
            f"rows ordered by something else. Allowed: {sorted(allowed)}"
        )

    def test_the_pipeline_column_is_among_them(self):
        # The one added with the pipeline filter, and the reason this guardrail exists:
        # sorting by pipeline is only reachable if `pipeline_name` is in the allowlist.
        assert "pipeline_name" in _declared_sort_fields(_EXECUTION_COLUMNS)
        assert "pipeline_name" in _allowlist("_EXECUTION_SORT_SPEC", "_EXECUTION_UNIQUE_FIELD")


class TestPipelineColumnsSortFields:
    def test_every_pipeline_sort_field_is_allowlisted(self):
        declared = _pipeline_sort_field_map() | _declared_sort_fields(_PIPELINE_COLUMNS)
        allowed = _allowlist("_PIPELINE_SORT_SPEC", "_PIPELINE_UNIQUE_FIELD")

        assert declared, "found no sortField declarations — the regex has gone stale"
        assert declared <= allowed, (
            f"pipeline columns declare sort fields the API cannot sort by: "
            f"{sorted(declared - allowed)}. Allowed: {sorted(allowed)}"
        )


class TestTheAllowlistsThemselves:
    """The parses must fail loudly, not silently pass."""

    def test_both_allowlists_are_populated(self):
        # If a rename made `_dict_keys` return nothing, every subset assertion above
        # would pass vacuously.
        assert len(_allowlist("_EXECUTION_SORT_SPEC", "_EXECUTION_UNIQUE_FIELD")) >= 4
        assert len(_allowlist("_PIPELINE_SORT_SPEC", "_PIPELINE_UNIQUE_FIELD")) >= 4

    def test_the_unique_cursor_key_is_not_offered_to_clients(self):
        # It is in the spec to stabilise cursor pages, not for a client to sort by.
        assert "execution_id" not in _allowlist("_EXECUTION_SORT_SPEC", "_EXECUTION_UNIQUE_FIELD")
        assert "pipeline_id" not in _allowlist("_PIPELINE_SORT_SPEC", "_PIPELINE_UNIQUE_FIELD")
