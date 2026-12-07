"""Every `{{...}}` in a shipped PIPELINE body must name a real resolver namespace.

Two delimiters coexist in template bodies and they are NOT interchangeable:

* ``${name}`` is a TEMPLATE variable, substituted at import by
  ``templates.domain.substitution``.
* ``{{...}}`` is the DESTINATION's own syntax, which Templates deliberately never
  substitutes and deliberately never validates (``templates.domain.validation``:
  "a ``{{...}}`` token belongs to the destination's own templating and is the
  destination's to validate").

For a PROMPT destination that is right — ``{{transcript}}`` is a slot the prompt engine
fills. For a PIPELINE destination the destination is the node middleware's
``resolve_node_variables``, which matches only ``{{nodes.<alias>.<path>}}``, raises for
exactly one thing (``{{prev.*}}``), and otherwise leaves a reference **VERBATIM** with a
warning. So a bare ``{{coarse_fps}}`` does not fail — it travels onward AS DATA, which is
worse than an error because nothing reports it.

That silent passthrough is the actual harm, measured twice. ``external-sfn-step``'s
``input_template`` asked for ``{{asset_id}}`` against an envelope spelling it ``assetId``;
the literal ``"{{asset_id}}"`` became a path segment in the staged object key and the
external machine's output prefix, so every asset and every re-run wrote to the same key
and overwrote the previous run's results, with every step reporting success
(``s3://…/media-lake-staging/default/{{asset_id}}/northwind2.mp4``, observed live). A
node using ``"frames/{{nodes.…}}/"`` as an S3 key prefix had the same shape.

Note on ``VAR_005``: ``pipelines.domain.variable_resolver`` DOES reject an unknown
namespace with ``VAR_005``, and this test used to cite that as the failure mode. It is not
reachable on the execution path — ``validate_references`` walks ``node.configuration`` but
has zero callers, and the resolver class is instantiated only by the ``manage_variables``
API route. The guard is kept because bare references are genuinely dangerous; the danger
is silence, not a raised error.

That combination is why this went unnoticed: the templates lint skips ``{{...}}`` by
design, the manifest still counts the name as "used" so it is not flagged dead, and no
unit test resolves a shipped body. Six shipped pipeline versions carried it, found only
by deploying and trying to run one.

This test closes the gap on the pipeline side, which is where the knowledge lives.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from domain.variable_resolver import NAMESPACES

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"

#: Same shape the resolver matches, so this cannot drift from what actually runs.
_TOKEN = re.compile(r"(?<!\\)\{\{\s*([^}]+?)\s*\}\}")

#: The THIRD dialect, and a legitimate one: ``{{ref:<logical-id>}}`` is a cross-resource
#: reference that ``templates.domain.resource_refs`` rewrites into a real id at import, so
#: it never reaches the pipeline resolver. The ``ref:`` prefix is the whole discriminator —
#: see that module on why dottedness was tried as the discriminator and abandoned.
_RESOURCE_REF_PREFIX = "ref:"

#: The FOURTH dialect: a config key whose value is a template the NODE renders itself,
#: against its own input, with its own vocabulary. These never reach the pipeline
#: resolver, so the namespace rule does not apply inside them.
#:
#: ``external-sfn-step.input_template`` is the case in hand. Its handler compiles
#: ``\{\{([a-zA-Z0-9_.]+)\}\}`` — no namespace segment — and resolves against the trigger
#: envelope after passing it through the resolver's OWN ``with_trigger_spelling_aliases``,
#: so the two surfaces cannot disagree about what a field is called. Bare ``{{asset_id}}``
#: and ``{{uri}}`` are the documented spellings there: all three of that node's shipped
#: presets use them, and they were never flagged only because presets live under
#: ``extensions/nodes/`` rather than this glob.
#:
#: ``{{uri}}`` in particular is EXPECTED not to resolve — a manual/Asset Bin trigger
#: carries only ``asset_id`` — and left verbatim on purpose: ``_stage_input_object`` sees a
#: value that is not an ``s3://`` URI and falls back to resolving the asset's real source.
#: Rewriting it to ``${uri}`` to satisfy a namespace rule would replace a working fallback
#: with an undeclared template variable, so a false positive here is not harmless.
#:
#: That surface is covered by the node's own tests
#: (``external-sfn-step/1.0.0/tests/test_render_input_template.py``), which is where the
#: knowledge of its vocabulary lives.
_NODE_OWNED_TEMPLATE_KEYS = frozenset({"input_template"})

#: A per-iteration scope, not a global resolver namespace. A ``map-items`` node runs its
#: processor once per chunk with that chunk's payload as the processor's input, and the
#: processor's own config resolves references like ``{{items.0.frameUri}}`` against THAT
#: payload (an ``items`` array), the same way ``input_template`` resolves against the
#: trigger envelope. So an ``items.*`` reference inside a fanned-out processor is a
#: legitimate runtime binding the pipeline resolver never sees, and asserting it against
#: the global namespace set is a false positive. Tolerated here rather than added to the
#: resolver's ``NAMESPACES`` because it is not a top-level pipeline scope — it exists only
#: inside a map-items iteration.
_ITERATION_SCOPES = frozenset({"items"})


#: The FIFTH dialect: the pipeline-state group key (``settings.state.groupKey`` and
#: ``groupKeyByOrigin``). The TRIGGER worker resolves it against the run's normalized
#: trigger output before the execution starts (``pipelines.domain.state_group``), with
#: its own ``{{trigger.<path>}}`` vocabulary, and refuses a start whose key does not
#: resolve; the node middleware never sees it. Validation checks it with ``PIPE_049``.
_TRIGGER_RESOLVED_KEYS = frozenset({"groupKey", "groupKeyByOrigin"})


def _pipeline_resolved_references(body: object) -> list[str]:
    """Every ``{{...}}`` the PIPELINE resolver will actually see.

    Walks dict VALUES rather than the raw file text, for two reasons: it is the only way
    to know a reference sits inside a node-owned subtree, and it matches the resolver,
    whose ``_validate_dict_references`` iterates ``d.values()`` and so never looks at keys
    either.
    """
    found: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, str):
            found.extend(match.group(1) for match in _TOKEN.finditer(value))
        elif isinstance(value, dict):
            for key, child in value.items():
                if key in _NODE_OWNED_TEMPLATE_KEYS or key in _TRIGGER_RESOLVED_KEYS:
                    continue
                walk(child)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(body)
    return found


def _pipeline_bodies() -> list[Path]:
    return sorted(_PIPELINES.rglob("body.json"))


def test_there_are_shipped_pipeline_bodies_to_check() -> None:
    """Guard against the glob silently matching nothing."""
    assert len(_pipeline_bodies()) >= 5


def test_the_walk_still_finds_references() -> None:
    """Guard against the structural walk silently matching nothing.

    The namespace assertion below is vacuously true if the walk stops finding anything —
    a refactor that broke it would turn every parametrised case green rather than red.
    """
    total = sum(
        len(_pipeline_resolved_references(json.loads(p.read_text(encoding="utf-8"))))
        for p in _pipeline_bodies()
    )
    assert total >= 50


def test_node_owned_templates_are_skipped_but_their_siblings_are_not() -> None:
    """Pin the exclusion's shape: it is keyed, not recursive-by-value.

    A bare reference must still be caught when it sits NEXT TO a node-owned template in
    the same configuration — the exclusion is one key, not the whole node.
    """
    body = {
        "nodes": [
            {
                "configuration": {
                    "input_template": {"uuid": "{{asset_id}}", "in": {"s3uri": "{{uri}}"}},
                    "target_registration_id": "{{coarse_fps}}",
                }
            }
        ]
    }
    assert _pipeline_resolved_references(body) == ["coarse_fps"]


@pytest.mark.parametrize(
    "body_path", _pipeline_bodies(), ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}"
)
def test_every_reference_names_a_real_namespace(body_path: Path) -> None:
    """A bare ``{{name}}`` in pipeline-resolved config is a run-breaking authoring error.

    The fix is usually ``${name}`` — the author meant a template variable substituted at
    import, not a runtime reference. Bare names inside a node-owned template key are a
    different dialect and are skipped; see ``_NODE_OWNED_TEMPLATE_KEYS``.
    """
    body = json.loads(body_path.read_text(encoding="utf-8"))
    offenders: list[str] = []
    for reference in _pipeline_resolved_references(body):
        if reference.startswith(_RESOURCE_REF_PREFIX):
            continue
        namespace = reference.split(".")[0].strip()
        if namespace in _ITERATION_SCOPES:
            # A map-items processor resolves this against its own per-chunk payload,
            # not the pipeline resolver — see _ITERATION_SCOPES.
            continue
        if namespace not in NAMESPACES:
            offenders.append(reference)

    assert not offenders, (
        f"{body_path.relative_to(_PIPELINES)} references "
        f"{sorted(set(offenders))} as {{{{...}}}}, but none of those is a resolver "
        f"namespace ({sorted(NAMESPACES)}). The node middleware leaves an unknown "
        "reference VERBATIM, so the literal travels onward as data and nothing fails. "
        "Use ${name} for a template variable."
    )


@pytest.mark.parametrize(
    "body_path", _pipeline_bodies(), ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}"
)
def test_every_template_variable_is_a_plain_scalar_or_string(body_path: Path) -> None:
    """`${name}` must sit where a substituted value is legal — inside a JSON string.

    A raw `${name}` outside quotes would not be valid JSON at all, so this mostly
    documents intent; it also fails fast if a body is ever hand-edited into invalid JSON.
    """
    json.loads(body_path.read_text(encoding="utf-8"))
