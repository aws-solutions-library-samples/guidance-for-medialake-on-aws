"""`BindingSet` must expose every binding, because three call sites depended on it.

`_bindings_for` returns a `BindingSet` — the type that replaced a single `BindingProjection`
when retrieval fanned out across projections — and three places still reached for a `.bindings`
attribute it never had. Both reachable paths answered `500`:

* ``GET /config/settings/search/fields`` — the editor's list of bindable fields, so an author
  could not discover a field to bind at all;
* ``_capabilities_for`` — the publish gate's capability CEILING, which is the half that stops a
  profile binding a field Schema never marked searchable.

Nothing caught it because neither path had a test that exercised a populated `BindingSet`, and
`AttributeError` on a missing attribute is only raised when the line actually runs.

Merging by field id is safe because a logical field is bound in exactly one projection — the
same premise `resolve_any` rests on — and the tests below pin that, plus the determinism that
protects the answer if the premise is ever violated.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# `src/config` on the path, the same way the sibling domain suites do it: the config conftest
# adds `src/config/api` (so route modules can `from handler import app`), which does not make
# `domain` importable.
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

from domain.search_binding import (  # noqa: E402
    BindingProjection,
    BindingSet,
    FieldBinding,
    Operation,
)


def _binding(field_id: str, projection: str, path: str) -> FieldBinding:
    return FieldBinding(
        field_id=field_id,
        projection=projection,
        projection_revision=1,
        mapping_type="keyword",
        operation_fields={Operation.FILTER: path},
        logical_name=field_id.replace("fld-", ""),
    )


def _projection(name: str, *bindings: FieldBinding) -> BindingProjection:
    return BindingProjection(
        projection=name,
        revision=1,
        manifest_hash="h",
        bindings={b.field_id: b for b in bindings},
    )


def test_the_attribute_the_call_sites_used_does_not_exist() -> None:
    """States the bug as a fact, so a future re-add of `.bindings` is a deliberate act."""
    assert not hasattr(BindingSet(), "bindings")


def test_all_bindings_spans_every_projection() -> None:
    """The asset and segment projections each bind their own fields; both must appear."""
    subject = BindingSet(
        {
            "asset": _projection("asset", _binding("fld-a", "asset", "a")),
            "segment": _projection("segment", _binding("fld-s", "segment", "s")),
        }
    )
    assert sorted(subject.all_bindings()) == ["fld-a", "fld-s"]


def test_an_empty_set_is_an_empty_dict_not_an_error() -> None:
    """A fresh tenant with no activated revision must render an empty picker, not a 500."""
    assert BindingSet().all_bindings() == {}


def test_the_merge_is_deterministic_in_sorted_projection_order() -> None:
    """If one field ever appeared in two projections, the answer must not depend on dict order."""
    subject = BindingSet(
        {
            "segment": _projection("segment", _binding("fld-x", "segment", "seg")),
            "asset": _projection("asset", _binding("fld-x", "asset", "ast")),
        }
    )
    assert subject.all_bindings()["fld-x"].projection == "asset"


def test_it_returns_the_binding_objects_not_just_ids() -> None:
    """Both callers read `operation_fields` off the value, so ids alone would not serve."""
    subject = BindingSet({"asset": _projection("asset", _binding("fld-a", "asset", "path-a"))})
    binding = subject.all_bindings()["fld-a"]
    assert binding.operation_fields[Operation.FILTER] == "path-a"


@pytest.mark.parametrize("method", ["of", "resolve_any", "binding_for", "projections", "as_wire"])
def test_the_existing_accessors_are_untouched(method: str) -> None:
    """`all_bindings` is additive: nothing that resolved clauses before may have changed."""
    assert callable(getattr(BindingSet(), method))
