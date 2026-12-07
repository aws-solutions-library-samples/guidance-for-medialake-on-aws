"""Guardrail: gate G15's reference rules are the node variable resolver's rules.

G15 (``scripts/extlint/gates_handles.py``) decides statically whether a shipped
``{{nodes.<alias>.output.<path>}}`` will resolve. Two of its rules are copies of runtime
behaviour, and a copy that drifts from its original makes the gate answer a different
question from the one production asks:

* **snake_case spellings of a trigger's keys resolve.** The resolver aliases every
  camelCase key of a ``trigger-output/`` payload (``asset_id`` for ``assetId``); G15
  accepts the same spelling for ``category: trigger`` producers. If the two ``_snake``
  functions disagreed, G15 would pass references the resolver leaves as literal text.
* **a path the resolver cannot match is refused.** The resolver's pattern admits
  dotted names and ``[n]`` list indexes, so a ``*`` or an empty ``[]`` in a body's
  reference is never substituted. G15 reports it; this pins that G15's notion of "resolvable syntax" is
  the resolver's.

The end-to-end version of the same claim — every shipped trigger reference, resolved by
the real resolver against the real worker's output — is
``backend/tests/pipelines/test_trigger_output_schema.py``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
_RESOLVER = (
    REPO_ROOT
    / "layers"
    / "node-middleware-python"
    / "python"
    / "medialake_node_core"
    / "node_variable_resolver.py"
)


def _load_resolver():
    spec = importlib.util.spec_from_file_location("_g15_rules_resolver", _RESOLVER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_gate():
    scripts = str(REPO_ROOT / "scripts")
    if scripts not in sys.path:
        # Appended, not prepended: nothing in scripts/ may shadow a real import.
        sys.path.append(scripts)
    from extlint import gates_handles  # noqa: PLC0415

    return gates_handles


resolver = _load_resolver()
gate = _load_gate()


def _trigger_keys() -> set[str]:
    """Every key segment the trigger manifests declare — the keys aliasing applies to."""
    keys: set[str] = set()
    for manifest in (REPO_ROOT / "extensions" / "nodes").glob("*/*/node-manifest.json"):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if data.get("category") != "trigger":
            continue
        for handle in (data.get("connections") or {}).get("outputs") or []:
            for field in handle.get("output_schema") or []:
                keys.update(field["path"].replace("[]", "").split("."))
    return keys - {"*"}


def test_there_are_trigger_keys_to_compare() -> None:
    assert {"assetId", "triggeredBy", "representationId", "metaVersion"} <= _trigger_keys()


@pytest.mark.parametrize("key", sorted(_trigger_keys() | {"contentHash", "HTTPStatus", "a1B"}))
def test_the_snake_case_rule_is_the_resolvers(key: str) -> None:
    assert gate._snake(key) == resolver._snake(key)


@pytest.mark.parametrize(
    "path",
    [
        "asset_id",
        "conditions.diar.metaVersion",
        "segments[].payload",
        "conditions.*.version",
        "segments[0].payload",
        "segments[-1]",
        "segments.0.payload",
        "segments[x]",
    ],
)
def test_resolvable_syntax_is_the_resolvers(path: str) -> None:
    runtime = resolver._NODES_PATTERN.fullmatch(f"{{{{nodes.a.output.{path}}}}}") is not None
    assert (gate.RUNTIME_PATH.fullmatch(path) is not None) == runtime


@pytest.mark.parametrize(
    "default",
    [
        '"center_crop"',
        '"1080"',
        "1080",
        "-1.5",
        "true",
        "false",
        "null",
        '["9x16"]',
        "{}",
        "x",
        "'x'",
    ],
)
def test_default_grammar_is_the_resolvers(default: str) -> None:
    """A `??` default G15 accepts is one the resolver parses; anything else leaves the
    WHOLE reference as literal text in the node (the social-reframe aspect_ratios bug)."""
    runtime = (
        resolver._NODES_PATTERN.fullmatch(f"{{{{nodes.a.output.p ?? {default}}}}}") is not None
    )
    assert (gate.RUNTIME_DEFAULT.fullmatch(default) is not None) == runtime


def test_an_array_default_is_not_in_the_grammar() -> None:
    assert resolver._NODES_PATTERN.fullmatch('{{nodes.a.output.p ?? ["9x16"]}}') is None
    assert gate.RUNTIME_DEFAULT.fullmatch('["9x16"]') is None


class TestResolves:
    KNOWN = gate._declared_paths(
        {
            "output_schema": [
                {"path": "subject.assetId"},
                {"path": "conditions.*.metaVersion"},
                {"path": "segments[].payload"},
            ]
        }
    )

    def test_a_parent_of_a_declared_path(self) -> None:
        assert gate._resolves("subject", self.KNOWN, trigger=False)
        assert gate._resolves("segments", self.KNOWN, trigger=False)

    def test_a_wildcard_matches_one_author_chosen_segment(self) -> None:
        assert gate._resolves("conditions.diar.metaVersion", self.KNOWN, trigger=False)
        assert not gate._resolves("conditions.diar.x.metaVersion", self.KNOWN, trigger=False)
        assert not gate._resolves("conditions.diar.version", self.KNOWN, trigger=False)

    def test_snake_case_resolves_only_for_a_trigger(self) -> None:
        assert gate._resolves("subject.asset_id", self.KNOWN, trigger=True)
        assert gate._resolves("conditions.diar.meta_version", self.KNOWN, trigger=True)
        assert not gate._resolves("subject.asset_id", self.KNOWN, trigger=False)

    def test_a_list_index_resolves_against_the_declared_list(self) -> None:
        for path in ("segments[0].payload", "segments[-1].payload", "segments.0.payload"):
            assert gate._resolves(gate._schema_path(path), self.KNOWN, trigger=False), path
        assert not gate._resolves(gate._schema_path("segments[0].nope"), self.KNOWN, trigger=False)

    def test_a_default_does_not_hide_the_reference(self) -> None:
        match = gate.REFERENCE.fullmatch('{{nodes.a.output.segments[0].payload ?? "x"}}')
        assert match and match.group(2) == "segments[0].payload"
        assert match.group(3) == '"x"'

    def test_an_undeclared_path_does_not(self) -> None:
        assert not gate._resolves("subject.entityId", self.KNOWN, trigger=True)


def _trigger_param_reads() -> list[tuple[str, str, str, set[str]]]:
    """``(body, alias, name, declared)`` for every shipped read of a trigger's
    ``output.params.<name>`` whose trigger node declares ``eventParams``."""
    out = []
    resources = REPO_ROOT / "extensions" / "templates" / "resources"
    for body_path in sorted(resources.glob("*/*/*/body.json")):
        raw = body_path.read_text(encoding="utf-8")
        body = json.loads(raw)
        declared = {
            (n.get("alias") or n.get("instanceId") or ""): set(n["eventParams"])
            for n in body.get("nodes") or []
            if isinstance(n.get("eventParams"), dict) and n["eventParams"]
        }
        for match in gate.REFERENCE.finditer(raw):
            alias, path = match.group(1), match.group(2)
            if alias in declared and path.startswith("params."):
                name = path.split(".", 2)[1]
                out.append((body_path.parent.as_posix(), alias, name, declared[alias]))
    return out


def test_a_triggers_event_params_are_what_its_params_reads_may_name() -> None:
    """G15 admits ``{{nodes.<trigger>.output.params.<name>}}`` when the trigger node's own
    ``eventParams`` declares ``<name>``: the trigger worker copies exactly the declared
    facts into the run's params (``domain.event_params.extract_event_params``). Every
    shipped read of that shape names a declared fact, so the rule admits nothing the
    worker would not supply."""
    reads = _trigger_param_reads()
    assert reads, "no shipped body reads a declared event param; the rule is untested"
    undeclared = [(b, a, n) for b, a, n, declared in reads if n not in declared]
    assert undeclared == []
