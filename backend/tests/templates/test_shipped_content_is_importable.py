"""Every shipped resource body must satisfy its destination's create contract.

This is the gate whose absence let two whole resource kinds ship unimportable.
Publish validates a manifest against the templates JSON Schema and stops there —
so a body that no destination route could accept publishes cleanly, and the only
thing that ever notices is a user watching an import fail. Two shipped kinds
failed this way: a prompt shipped as bare markdown and a schema shipped as a
raw JSON Schema document.

**Why it lives in CI and not in the publisher.** The check needs the destination
domains' request models, and the templates-publisher Lambda bundles only
templates plus its layers — it cannot import ``prompts.api.models`` at runtime.
The monorepo test environment can. So this runs where both codebases exist, which
is also the last moment before content is committed: a build failure rather than
a runtime discovery.

What it asserts, per shipped resource:

1. the body the engine WOULD send (authored body + the injected display-name
   field its destination names) validates against that destination's own
   ``BaseRequest`` model — which forbids extras, so a stray field fails too;
2. resources on the known-unimportable list are **still** unimportable, so a fix
   comes here and deletes the entry rather than leaving a stale exclusion.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from tests.shipped_templates import shipped_resource_manifests

_REPO = Path(__file__).resolve().parents[3]
_CATALOG = _REPO / "extensions" / "templates" / "resources"
_src = str(_REPO / "backend" / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


#: Destination → the request model its create route parses. Only destinations whose
#: owning service exposes an importable model appear; `pipelines` lives in a route
#: module whose bare ``domain.*`` imports collide with this suite's aliasing, and
#: `nodes` has no shipped content to check.
_CONTRACTS: dict[str, tuple[str, str]] = {
    "prompts": ("prompts.api.models", "CreatePromptRequest"),
    # No `schemas`. Its V2 request model, `CreateBlockRequest`, lives in the route module
    # `schema.api.routes.blocks`, whose bare `domain.*` imports resolve to `templates.domain`
    # in this session — the same aliasing that keeps `pipelines` out of this gate. The check
    # did not go missing: `backend/tests/schema/test_shipped_block_bodies_are_creatable.py`
    # validates all 29 shipped bodies where `domain` binds correctly, and asks more than a
    # model can (that every `fieldId` resolves to the catalog, that the scope/plane pair is
    # governed, and that relationship and keyPolicy pair with the scope).
    #
    # No `agents` / `skills` here either, and for a stronger reason than aliasing. The change
    # moves templates' agent and skill creation onto the agents API: the shipped agent and
    # skill bodies are now the agents API `Agent` + first `AgentVersion` and `Skill` + first
    # `SkillVersion` documents, not the flat `POST /agents` / `POST /agents/skills` request
    # shapes `CreateAgentRequest` / `CreateSkillRequest` parse. Their gate is
    # ``TestShippedAgentAndSkillBodiesValidateAgainstC1`` below, which validates every
    # shipped body against the agents API's own schemas in ``docs/api/agents.yaml`` — the normative
    # contract — rather than against a destination Pydantic model that is migrating to the agents
    # API
    # in a sibling domain under the same plan.
}

#: Shipped resources that CANNOT satisfy their destination today, and why. Each
#: entry is a live failure reproduced by ``test_the_known_failures_still_fail``,
#: so fixing one turns that test red and the fixer deletes the line.
#:
#: Empty: the one entry here was ``sports-review-agent@1.0.0``, whose dict
#: ``instructions`` could not satisfy the agent contract. The change retired the
#: whole 1.x agent line and replaced it with a 2.0.0 first version in the agents API shape, so
#: there is no longer a shipped version that fails its contract.
_KNOWN_UNIMPORTABLE: dict[tuple[str, str], str] = {}


def _shipped() -> list[tuple[str, str, dict, Any]]:
    """Every shipped resource as ``(entry_id, version, manifest, decoded_body)``."""
    out: list[tuple[str, str, dict, Any]] = []
    for manifest_path in shipped_resource_manifests():
        manifest = yaml.safe_load(manifest_path.read_text())
        spec = manifest.get("spec", {})
        body_name = (spec.get("body") or {}).get("path", "")
        body_path = manifest_path.parent / body_name
        if not body_name or not body_path.is_file():
            continue
        from templates.domain.manifests import decode_resource_body

        out.append(
            (
                manifest_path.parent.parent.name,
                manifest_path.parent.name,
                manifest,
                decode_resource_body(
                    body_path.read_bytes(), (spec.get("body") or {}).get("content_type")
                ),
            )
        )
    return out


def _inputs(destination: str) -> Any:
    """`RenderInputs` carrying only what the shaping reads: destination + name_field."""
    from templates.domain.body_render import RenderInputs
    from templates.infra.destinations import DESTINATION_SPECS

    return RenderInputs(
        resource_logical_id="",
        destination=destination,
        source_resource_id="",
        resolved_version="",
        name_field=DESTINATION_SPECS[destination].name_field,
    )


def _engine_body(manifest: dict, body: Any) -> tuple[str, dict]:
    """What ``_build_create_body`` sends, without the AWS-bound half of the task.

    Calls the engine's OWN shaping function (``body_render.shape_for_destination``)
    rather than rebuilding it here. It used to rebuild those three lines and pin them by
    MATCHING THE PRODUCTION SOURCE TEXT — which is a mirror, and a mirror is exactly
    the coverage that stays green while the engine changes underneath it. The empty
    ``name_field`` branch entity-views needs is what proved the point: a rebuilt copy
    would have injected an empty-string key and this gate would have called the
    result valid.
    """
    from templates.domain.body_render import shape_for_destination
    from templates.domain.import_plan import destination_for_kind

    destination = destination_for_kind(manifest["metadata"]["kind"])
    # `name_field` comes off the SPEC, not a literal: it is the field the shaping injects
    # into, and entity-views declares it EMPTY — the case a rebuilt copy of this shaping
    # would have got wrong.
    inputs = _inputs(destination)
    return destination, shape_for_destination(
        body, inputs, display_name=manifest["metadata"]["name"]
    )


def _model(destination: str):
    module_name, class_name = _CONTRACTS[destination]
    module = __import__(module_name, fromlist=[class_name])
    return getattr(module, class_name)


_CHECKABLE = [
    pytest.param(entry_id, version, manifest, body, id=f"{entry_id}@{version}")
    for entry_id, version, manifest, body in _shipped()
    # Only `prompt` now. `agent` and `skill` bodies are the agents API documents and
    # are
    # validated against the agents API's own schemas in
    # ``TestShippedAgentAndSkillBodiesValidateAgainstC1``
    # rather than against the migrating destination request models (see ``_CONTRACTS``).
    if manifest["metadata"]["kind"] == "prompt"
]


class TestShippedBodiesSatisfyTheirDestination:
    @pytest.mark.parametrize(("entry_id", "version", "manifest", "body"), _CHECKABLE)
    def test_the_body_the_engine_sends_validates(
        self, entry_id: str, version: str, manifest: dict, body: Any
    ) -> None:
        if (entry_id, version) in _KNOWN_UNIMPORTABLE:
            pytest.skip(f"known unimportable: {_KNOWN_UNIMPORTABLE[(entry_id, version)]}")
        destination, sent = _engine_body(manifest, body)
        _model(destination).model_validate(sent)

    # Schema bodies are checked in full, but NOT here — see the note on `_CONTRACTS`. Their
    # gate is `backend/tests/schema/test_shipped_block_bodies_are_creatable.py`, which runs in
    # a session where `domain` binds to the schema domain.
    #
    # Parsing was never acceptance, which is why that gate asks more than a model: all four
    # Episodic Package entity types once satisfied the create model completely and were still
    # refused on every import, for a key policy naming a field they did not declare.

    @pytest.mark.parametrize(
        ("entry_id", "version"), sorted(_KNOWN_UNIMPORTABLE), ids=lambda v: str(v)
    )
    def test_the_known_failures_still_fail(self, entry_id: str, version: str) -> None:
        """A stale exclusion is worse than none: it claims a gap that closed."""
        match = [(m, b) for eid, ver, m, b in _shipped() if (eid, ver) == (entry_id, version)]
        assert match, f"{entry_id}@{version} is no longer shipped — delete its exclusion"
        manifest, body = match[0]
        destination, sent = _engine_body(manifest, body)
        with pytest.raises(ValidationError):
            _model(destination).model_validate(sent)

    def test_at_least_one_shipped_resource_per_checkable_kind(self) -> None:
        """A parametrized gate over an empty list passes forever."""
        kinds = {m["metadata"]["kind"] for _, _, m, _ in _shipped()}
        # `prompt` is validated here against its destination model.
        assert "prompt" in kinds
        # `schema` is shipped and deliberately not in `_CONTRACTS`; assert it is still shipped
        # so removing the last one cannot quietly empty the gate that DOES check it.
        assert "schema" in kinds
        # `agent` and `skill` are shipped and validated by the agents API gate below; assert they
        # are
        # still shipped so emptying the library cannot quietly empty that gate either.
        assert {"agent", "skill"} <= kinds

    def test_the_generic_shape_here_matches_the_engine(self) -> None:
        """This file rebuilds the engine's generic branch; hold the two together.

        The shaping moved into ``domain.body_render.shape_for_destination`` when the
        update planner needed the same function for base reconstruction — a base built
        with a different shape than the create used would read as drift in every field
        the two shapes disagree about, on every resource, forever. The assertion follows
        it there: what matters is that this gate validates the shape the engine actually
        sends, not which module holds the expression.
        """
        import inspect

        from templates.domain import body_render

        source = inspect.getsource(body_render.shape_for_destination)
        # The two lines this file mirrors, asserted verbatim-ish so a change to the
        # engine's shape cannot leave this gate quietly validating the wrong thing.
        assert "{**resolved, inputs.name_field: display_name}" in source
        assert '{inputs.name_field: display_name, "body": resolved}' in source

    def test_the_gate_calls_the_engine_rather_than_a_copy_of_it(self) -> None:
        """``_engine_body`` must go through production's own shaping function.

        This replaces a source-text pin over ``_build_create_body``. The pin held
        two literal lines, which is a mirror of the engine by another name: it
        cannot notice a NEW branch, and the empty-``name_field`` branch
        entity-views needs is exactly a new branch. Asserting the wiring instead
        means the gate is checking real behaviour by construction.
        """
        import inspect

        from templates.domain.body_render import shape_for_destination

        assert "shape_for_destination" in inspect.getsource(_engine_body)
        # The three shapes, driven through the real function.
        assert shape_for_destination({"draft": {}}, _inputs("prompts"), display_name="N") == {
            "draft": {},
            "name": "N",
        }
        assert shape_for_destination("# markdown", _inputs("prompts"), display_name="N") == {
            "name": "N",
            "body": "# markdown",
        }
        # A destination with NO display-name surface gets the authored body
        # untouched — no empty-string key, which a top-level
        # `additionalProperties: false` document would refuse with a 400.
        authored = {"schemaVersion": "1", "entityTypeId": "person"}
        assert (
            shape_for_destination(
                authored, _inputs("entity-views"), display_name="Person Entity View"
            )
            == authored
        )


class TestShippedEntityViewSeedsValidate:
    """Entity-view resources have no Pydantic request model — the request contract
    IS ``contracts/entity-view-definition/view-definition.schema.json``, and
    ``views_api`` validates every write against it. So this is the same gate, with
    the destination's real validator standing in for a request model."""

    _ENTITY_VIEWS = [
        pytest.param(entry_id, manifest, body, id=f"{entry_id}@{version}")
        for entry_id, version, manifest, body in _shipped()
        if manifest["metadata"]["kind"] == "entity-view"
    ]

    @staticmethod
    def _validator():
        from jsonschema import Draft202012Validator

        schema = json.loads(
            (
                _REPO / "contracts" / "entity-view-definition" / "view-definition.schema.json"
            ).read_text(encoding="utf-8")
        )
        return Draft202012Validator(schema)

    def test_there_is_shipped_entity_view_content(self) -> None:
        """A parametrized gate over an empty list passes forever."""
        assert len(self._ENTITY_VIEWS) >= 9

    @pytest.mark.parametrize(("entry_id", "manifest", "body"), _ENTITY_VIEWS)
    def test_the_body_the_engine_sends_validates(
        self, entry_id: str, manifest: dict, body: Any
    ) -> None:
        destination, sent = _engine_body(manifest, body)
        assert destination == "entity-views"
        # The engine injected nothing: the authored document IS the payload.
        assert sent == body, f"{entry_id}: the engine altered the authored definition"
        errors = sorted(self._validator().iter_errors(sent), key=lambda e: list(e.absolute_path))
        assert errors == [], [
            f"{'/'.join(str(p) for p in e.absolute_path)}: {e.message}" for e in errors
        ]

    @pytest.mark.parametrize(("entry_id", "manifest", "body"), _ENTITY_VIEWS)
    def test_no_seed_binds_a_workflow_action(
        self, entry_id: str, manifest: dict, body: Any
    ) -> None:
        """A platform-scope definition carries no tenant workflow
        bindings, and there is no tenant at the time a seed is authored. The
        Location mock's bound workflow action is impossible data (DESIGN says so
        outright); a seed that carried one would be unreachable AND wrong."""
        assert body.get("actions", []) == [], entry_id

    @pytest.mark.parametrize(("entry_id", "manifest", "body"), _ENTITY_VIEWS)
    def test_a_shipped_seed_matches_one_of_the_three_shapes_this_kind_has(
        self, entry_id: str, manifest: dict, body: Any
    ) -> None:
        """The three shapes an ``entity-view`` release can legally have.

        This started as a two-way split — hydrated platform seed, or archetype — and
        Episodic Package is the third: a CONCRETE, tenant-scope page for a
        named type, shipped as importable content. The old ``else`` branch demanded an
        ``entity_type_id`` variable of it and failed all four, which was the test
        classifying rather than checking. The discriminator is now the BODY (is the type
        a placeholder or a name?), because that is the actual difference between an
        archetype and a page.

        1. **Platform seed** (``spec.hydration.platform``, which every deployment
           hydrates) → ``scope: platform`` and no variables. Platform scope is what routes
           the create into the reserved SYSTEM partition; a seed without it would land in
           the installer's own tenant and no other tenant would ever resolve it. And
           hydration runs with nobody present, so a default-less variable could never be
           supplied. ``hydration.auto`` alone is FITNESS (importable with nobody present),
           not selection: a tenant-scope page can be fit, and making it platform scope
           would make it uninstallable, because no installer selects it and a tenant is
           refused ``ENTITYVIEW-005``.
        2. **Archetype** (``entityTypeId`` is ``${entity_type_id}``) → ``scope: tenant``
           and exactly that one variable. A composition with no type of its own.
        3. **Concrete tenant content** (``entityTypeId`` is a literal) → ``scope:
           tenant`` and NO variables. There is nothing to substitute: the type is named,
           and it is named by a schema the same package ships. ``scope: tenant`` is not a
           preference here — ``definition_gate`` fences platform scope to the deploy-time
           installer, so a tenant importing a platform-scope view is refused (005).
        """
        platform = bool((manifest["spec"].get("hydration") or {}).get("platform", False))
        variables = manifest["spec"].get("variables") or []
        entity_type_id = body["entityTypeId"]

        if platform:
            assert body.get("scope") == "platform", entry_id
            assert variables == [], entry_id
        elif entity_type_id.startswith("${"):
            assert body.get("scope") == "tenant", entry_id
            assert [v["name"] for v in variables] == ["entity_type_id"], entry_id
            assert entity_type_id == "${entity_type_id}", entry_id
        else:
            assert body.get("scope") == "tenant", entry_id
            assert variables == [], entry_id

    @pytest.mark.parametrize(("entry_id", "manifest", "body"), _ENTITY_VIEWS)
    def test_a_concrete_tenant_view_names_a_type_some_shipped_schema_declares(
        self, entry_id: str, manifest: dict, body: Any
    ) -> None:
        """A shipped page for a type nothing ships is a page nobody can import.

        A concrete tenant-scope view binds ``entityTypeId`` LITERALLY, and the semantic gate
        refuses a definition whose type does not exist (002). So the type has to come
        from somewhere: either a shipped ``entity-types`` schema release, or the
        auto-seeded system catalog. This row exists because a review found the mirror
        failure in the platform seeds — ``featuredIn`` and ``shotAt`` are referenced by
        the shipped location/person seeds and **defined nowhere in the repo**, which no
        test could see because nothing checked the other end of the reference.
        """
        platform = bool((manifest["spec"].get("hydration") or {}).get("platform", False))
        entity_type_id = body["entityTypeId"]
        if platform or entity_type_id.startswith("${"):
            pytest.skip("platform seeds and archetypes are covered by their own rows")

        # Read off `scope`, not the retired `metadata.variant`: a V2 block declares which
        # family it serves in its BODY. The type name is the namespace minus its
        # `{scope}.` family qualifier, VERBATIM — `entity.review-subject` is the type
        # `review-subject` — because that is what the runtime mints: `type_slug_for`
        # strips the qualifier and returns the remainder unchanged, and
        # `normalise_publish_detail` uses it to set `name` on every V2 publish.
        #
        # This used to camelCase the leaf and claim the type was `reviewSubject`.
        # Nothing in the runtime camelCases anything, so that spelling existed only in
        # tests — the same fiction that let the shipped views bind `hasParticipant`
        # against a graph written with `has-participant`. It was invisible here because
        # every shipped view's `entityTypeId` is a single word (`person`, `topic`,
        # `episode`), so the two derivations agreed on all of them; the first
        # multi-word type to ship a view would have failed this row for the wrong
        # reason.
        #
        # Spelled out rather than imported from `entities.domain.schema_events`, which
        # is where `type_slug_for` actually lives: this is a `templates` suite, and each
        # domain puts its own `backend/src/{domain}` on `sys.path`, so `domain.*` here
        # resolves to the TEMPLATES `domain` package. Importing across domains is the
        # collision the per-domain test runner exists to prevent. Keep the two in step
        # by hand — the rule is one line and has a single documented definition.
        def _type_name(namespace: str) -> str:
            prefix = "entity."
            return namespace[len(prefix) :] if namespace.startswith(prefix) else namespace

        shipped_type_names = {
            _type_name(b["namespace"])
            for _eid, _ver, m, b in _shipped()
            if m["metadata"].get("kind") == "schema"
            and isinstance(b, dict)
            and b.get("scope") == "entity"
        }
        # The types the Schema service's system seeder plants on every deployment.
        seeded = {"person", "location", "narrative-location", "character", "production-location"}

        assert entity_type_id in (shipped_type_names | seeded), (
            f"{entry_id} binds entity type {entity_type_id!r}, which no shipped "
            f"entity-types schema declares and the system seeder does not plant"
        )


class TestThePromptResourceIsNowImportable:
    """The shipped prompt's body IS the Prompts v2 create payload."""

    def _prompt(self, version: str) -> tuple[dict, Any]:
        match = [
            (m, b)
            for eid, ver, m, b in _shipped()
            if eid == "review-system-prompt" and ver == version
        ]
        assert match, f"review-system-prompt@{version} is not shipped"
        return match[0]

    def test_the_new_version_validates_against_the_prompts_contract(self) -> None:
        from prompts.api.models import CreatePromptRequest

        manifest, body = self._prompt("1.0.0")
        destination, sent = _engine_body(manifest, body)
        assert destination == "prompts"
        parsed = CreatePromptRequest.model_validate(sent)
        # The display name is the engine's injection, under the contract's own field
        # — `name` in v2.
        assert parsed.name == "Review System Prompt"
        assert parsed.draft is not None
        # The two fields v2 requires with no default: omitting either is a 422. The
        # category is `vision` because the analyze-image node renders this prompt
        # with an image slot.
        assert parsed.draft.category == "vision"
        assert parsed.draft.modality_io.output == ["json"]
        # Role-tagged segments are v2's shape for what v1 called `components`: the
        # system instruction, then the image and the text instruction as user turns.
        assert [s.role for s in parsed.draft.segments] == ["system", "user", "user"]

    def test_the_render_time_variable_is_left_for_the_destination(self) -> None:
        """`{{max_words}}` must survive import unsubstituted (it is per-execution),
        and the prompt declares it as its OWN slot, next to the `image_url` slot the
        analyze-image node fills — the two variable systems stay apart."""
        _, body = self._prompt("1.0.0")
        assert "{{max_words}}" in json.dumps(body)
        assert [v["name"] for v in body["draft"]["slots"]] == ["image_url", "max_words"]

    def test_the_import_time_variable_channel_is_the_display_name(self) -> None:
        manifest, _ = self._prompt("1.0.0")
        declared = {v["name"]: v for v in manifest["spec"]["variables"]}
        assert declared["prompt_display_name"]["substitute_into"] == "display_name"
        # `max_words` is deliberately NOT declared. It used to be, on the belief that the
        # lint required every reference to be declared in either syntax — it never did;
        # the undeclared check only covers `${...}`, the syntax Templates substitutes.
        # The declaration therefore put `max_words` on the import form and discarded
        # whatever was supplied, because the value is the Prompts Service slot's and is
        # rendered per execution. Publish now refuses that shape
        # (`validate_body_variable_references`), so the display name is the ONLY
        # import-time channel this prompt has.
        assert "max_words" not in declared
        assert list(declared) == ["prompt_display_name"]

    def test_the_output_contract_pins_the_sibling_schema_now_that_it_is_major_one(
        self,
    ) -> None:
        """The prompt pins the package's sibling schema for real.

        This is the payoff of two changes. `SchemaRefRequest.major` is `ge=1`, and a
        schema created by an import used to publish at 0.1.0 — major 0 — so a
        schemaRef to a freshly imported schema could not validate at all and the
        prompt had to ship an inline `jsonSchema` instead. Schemas now start at
        1.0.0 (the 0.x line is gone; `draft`/`published`/`superseded` already carry
        "not yet a contract"), so major 1 is the imported schema's real line.

        The `schemaId` is a cross-resource reference: the target's id does not exist
        until the import creates it, so the manifest names the sibling by plan
        logical id and the engine rebinds.
        """
        from prompts.api.models import SchemaRefRequest
        from templates.domain.resource_refs import resource_ref_names

        _, body = self._prompt("1.0.0")
        contract = body["draft"]["outputContract"]
        assert "jsonSchema" not in contract
        ref = contract["schemaRef"]

        assert ref["major"] == 1
        # Major 0 remains unpinnable — that constraint did not move, the schema did.
        with pytest.raises(ValidationError):
            SchemaRefRequest.model_validate({**ref, "blockId": "blk-x", "major": 0})

        # The blockId is a rebound reference, not a literal id.
        assert resource_ref_names(ref["blockId"]) == {"schema.review.output"}

        # And with the minted id substituted, the ref satisfies the contract.
        parsed = SchemaRefRequest.model_validate({**ref, "blockId": "blk-abc123"})
        assert parsed.block_id == "blk-abc123"
        assert parsed.major == 1

    def test_the_schema_ref_carries_no_sub_collection(self) -> None:
        """The mismatch this used to guard against cannot happen any more.

        V1 resolved a pinned contract via ``GET /v1/schemas/{typedSchema}/{schemaId}/resolve``,
        so a ``typedSchema`` that disagreed with the referenced schema's declared variant was a
        404 at prompt publish — after the schema imported fine and the prompt created fine. The
        two declarations lived in different manifests, which is why nothing else would catch it
        and why this row existed.

        V2 resolves ``GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact``. A block id
        is globally unique and carries its own plane, so there is no second coordinate to
        disagree with — and ``SchemaRefRequest`` forbids extra keys, so a body still carrying
        one is refused at the API boundary rather than 404ing later.
        """
        from prompts.api.models import SchemaRefRequest

        _, body = self._prompt("1.0.0")
        ref = body["draft"]["outputContract"]["schemaRef"]
        assert set(ref) == {"blockId", "major"}

        with pytest.raises(ValidationError):
            SchemaRefRequest.model_validate(
                {"blockId": "blk-abc123", "major": 1, "typedSchema": "asset-schemas"}
            )


# ---------------------------------------------------------------------------
# Pipelines — the kind the matrix above cannot reach, checked structurally
# ---------------------------------------------------------------------------


_SHIPPED_PIPELINES = [
    pytest.param(entry_id, version, manifest, body, id=f"{entry_id}@{version}")
    for entry_id, version, manifest, body in _shipped()
    if manifest["metadata"]["kind"] == "pipeline"
]


class TestShippedPipelineBodiesFitThePipelinesContract:
    """The gap this closes: pipeline bodies were never contract-checked at all.

    ``_CHECKABLE`` covers ``{prompt, schema, agent, skill}`` because those four
    request models can be imported here. ``CreatePipelineRequest`` cannot — it lives
    in a route module whose bare ``domain.*`` imports collide with this suite's
    aliasing — so pipelines were simply skipped, silently. A shipped pipeline body
    that no route could accept therefore looked fine in every test: top-level
    ``nodes``/``edges`` with no ``configuration`` wrapper, nodes carrying only
    ``id``/``type`` where the contract requires ``instanceId``/``nodeType``/``alias``/
    ``category``/``executionPattern``, or node types that do not exist in the catalog.

    Since the model cannot be imported, this asserts the field set the engine's
    explicit pipelines branch depends on, plus the node-type existence the Pipelines
    create route enforces against the live catalog (PIPE_014).
    """

    #: Pipeline bodies that cannot satisfy the Pipelines create contract today, and
    #: why. Same ledger discipline as ``_KNOWN_UNIMPORTABLE``: each entry is a live
    #: failure, so fixing one turns its test red and the fixer deletes the line.
    KNOWN_BAD: dict[tuple[str, str], str] = {}

    @staticmethod
    def _node_dicts(body: Any) -> list[dict]:
        nodes = body.get("nodes") if isinstance(body, dict) else None
        return [n for n in (nodes or []) if isinstance(n, dict)]

    @staticmethod
    def _catalog_node_types() -> set[str]:
        """Every node type the catalog defines, from each node manifest's ``node_id``.

        Deliberately NOT the directory name: they differ (``extensions/nodes/
        video-media-info/`` publishes ``node_id: source-media-info``), and reading the
        directory would report every shipped pipeline as broken.
        """
        import json as _json

        types: set[str] = set()
        for manifest_path in (_REPO / "extensions" / "nodes").glob("*/*/node-manifest.json"):
            try:
                declared = _json.loads(manifest_path.read_text())
            except ValueError:  # pragma: no cover — a malformed manifest is its own bug
                continue
            node_id = declared.get("node_id") or declared.get("nodeId")
            if node_id:
                types.add(str(node_id))
        return types

    @pytest.mark.parametrize(("entry_id", "version", "manifest", "body"), _SHIPPED_PIPELINES)
    def test_every_node_declares_the_fields_the_contract_requires(
        self, entry_id: str, version: str, manifest: dict, body: Any
    ) -> None:
        if (entry_id, version) in self.KNOWN_BAD:
            pytest.skip(f"known bad: {self.KNOWN_BAD[(entry_id, version)]}")

        required = {"nodeType", "instanceId", "alias", "category", "executionPattern"}
        for node in self._node_dicts(body):
            present = {
                key
                for key in node
                # Accept either wire casing: BaseRequest sets populate_by_name.
                if key in required or _camel(key) in required
            }
            missing = required - {_camel(k) for k in present}
            assert not missing, (
                f"{entry_id}@{version} node {node.get('instanceId') or node.get('id')!r} "
                f"is missing {sorted(missing)} — POST /pipelines refuses it at parsing"
            )

    @pytest.mark.parametrize(("entry_id", "version", "manifest", "body"), _SHIPPED_PIPELINES)
    def test_every_node_type_exists_in_the_catalog(
        self, entry_id: str, version: str, manifest: dict, body: Any
    ) -> None:
        """The create route resolves node types against the live Nodes catalog and
        fails closed (PIPE_014), so a type with no directory can never deploy."""
        if (entry_id, version) in self.KNOWN_BAD:
            pytest.skip(f"known bad: {self.KNOWN_BAD[(entry_id, version)]}")

        catalog = self._catalog_node_types()
        for node in self._node_dicts(body):
            node_type = node.get("nodeType") or node.get("node_type") or node.get("type")
            assert node_type in catalog, (
                f"{entry_id}@{version} uses node type {node_type!r}, which does not "
                f"exist in extensions/nodes/ — the create route rejects it (PIPE_014)"
            )

    #: Shipped pipeline templates whose ``display_name`` default is a name POST
    #: /pipelines refuses. **Empty, and it must stay that way.**
    #:
    #: It was not empty. Every pipeline template that predates this gate defaulted to
    #: a name containing spaces, which the create route refuses with PIPE_004, so a
    #: user import of any of the ten failed at the pipeline — after the rest of the
    #: import had already been created. Reproduced live on two unrelated entries.
    #:
    #: Deploy-time hydration did not hit it, which is why it survived:
    #: ``platform_template_seeder.py`` hyphenated the default at SYNTH time before
    #: handing it to the hydration CR, so the one exercised caller was the one that
    #: did not use the value as authored. Each entry got a PATCH release with a legal
    #: default (bodies byte-identical) and that rewrite was deleted, so both callers
    #: now send the same bytes.
    KNOWN_BAD_DISPLAY_NAME_DEFAULT: dict[str, str] = {}

    #: Individual pipeline-template VERSIONS whose display-name default is illegal but
    #: whose resource id is NOT uniformly broken — superseded versions kept because a
    #: published version is immutable. Separate from the id-keyed ledger above so that
    #: one records "this entry is broken" and this one records history.
    #:
    #: Emptied when pipeline names began accepting spaces and punctuation: every entry
    #: here was a superseded version defaulting to a spaced name ('Default Video
    #: Pipeline', 'Sports Review', ...), and all of them are now accepted as authored.
    KNOWN_BAD_DISPLAY_NAME_DEFAULT_VERSIONS: dict[tuple[str, str], str] = {}

    #: The PIPE_004 rule exactly as the Pipelines create route enforces it, loaded by
    #: FILE PATH rather than imported. ``pipelines.domain.validation`` pulls in
    #: ``.models``, whose bare ``domain.produced_ref`` import collides with this suite's
    #: aliasing — the same reason ``CreatePipelineRequest`` is absent from
    #: ``_CONTRACTS``. ``pipeline_name.py`` is stdlib-only for exactly this reason, so
    #: loading it standalone runs the real rule: retyping it here would let the two
    #: drift silently, which is the whole failure mode this file exists to prevent.
    _NAME_RULE_SOURCE = _REPO / "backend" / "src" / "pipelines" / "domain" / "pipeline_name.py"

    @classmethod
    def _name_rule(cls) -> Any:
        """Return ``pipeline_name_errors`` — ``[]`` means POST /pipelines accepts it."""
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "_pipelines_name_rule_for_templates_gate", cls._NAME_RULE_SOURCE
        )
        assert spec and spec.loader, (
            f"could not load the pipeline name rule from "
            f"{cls._NAME_RULE_SOURCE.relative_to(_REPO)} — it moved, and this gate is "
            "now checking nothing"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.pipeline_name_errors

    @staticmethod
    def _display_name_defaults(manifest: dict) -> list[dict]:
        return [
            variable
            for variable in (manifest.get("spec", {}).get("variables") or [])
            if variable.get("substitute_into") == "display_name"
            and variable.get("default") is not None
        ]

    def test_the_name_rule_is_still_where_this_reads_it(self) -> None:
        """Guard the guard: a parse that silently fails would pass every default."""
        name_errors = self._name_rule()
        assert name_errors("Sports-Review") == []
        # The live PIPE_004 failure — a space — is now a legal name.
        assert name_errors("Sports Review") == []
        assert name_errors("")
        assert name_errors("!!!")
        assert name_errors("a" * 129)
        assert name_errors("zero\u200bwidth")

    @pytest.mark.parametrize(("entry_id", "version", "manifest", "body"), _SHIPPED_PIPELINES)
    def test_the_display_name_default_is_a_name_the_route_accepts(
        self, entry_id: str, version: str, manifest: dict, body: Any
    ) -> None:
        """A `display_name` default that PIPE_004 rejects is a broken package.

        The display name does not live in the body — it arrives as an import-time
        variable substituted into `display_name`, so neither the body
        contract checks above nor the manifest JSON Schema ever look at it. The
        Pipelines create route then validates it (PIPE_004, ``pipeline_name.py``).

        `Sports Review` — a space — was the shipped default, and every import that
        did not override it failed with
        ``PIPE_004 · Pipeline name must start with an alphanumeric character…``
        after the schema, prompt and agent had already been created.
        """
        if (entry_id, version) in self.KNOWN_BAD:
            pytest.skip(f"known bad: {self.KNOWN_BAD[(entry_id, version)]}")
        if entry_id in self.KNOWN_BAD_DISPLAY_NAME_DEFAULT:
            pytest.skip(
                f"known bad display-name default: {self.KNOWN_BAD_DISPLAY_NAME_DEFAULT[entry_id]}"
            )
        if (entry_id, version) in self.KNOWN_BAD_DISPLAY_NAME_DEFAULT_VERSIONS:
            pytest.skip(
                "known bad display-name default: "
                f"{self.KNOWN_BAD_DISPLAY_NAME_DEFAULT_VERSIONS[(entry_id, version)]}"
            )

        name_errors = self._name_rule()

        defaults = self._display_name_defaults(manifest)
        assert defaults, (
            f"{entry_id}@{version} declares no display_name default — an import that "
            "does not supply one has no name to send"
        )
        for variable in defaults:
            default = str(variable["default"])
            errors = name_errors(default)
            assert not errors, (
                f"{entry_id}@{version} defaults {variable['name']}={default!r}, which "
                f"POST /pipelines rejects with PIPE_004: {errors}"
            )

    @pytest.mark.parametrize(
        "entry_id", sorted(KNOWN_BAD_DISPLAY_NAME_DEFAULT), ids=lambda v: str(v)
    )
    def test_the_known_bad_display_name_defaults_are_still_bad(self, entry_id: str) -> None:
        """A stale exclusion claims a gap that closed."""
        name_errors = self._name_rule()
        shipped = [(ver, m) for eid, ver, m, _ in _shipped() if eid == entry_id]
        assert shipped, f"{entry_id} is no longer shipped — delete its exclusion"

        offending = [
            (ver, variable["default"])
            for ver, manifest in shipped
            for variable in self._display_name_defaults(manifest)
            if name_errors(str(variable["default"]))
        ]
        assert offending, (
            f"every shipped version of {entry_id} now defaults to a name POST /pipelines "
            "accepts — remove it from KNOWN_BAD_DISPLAY_NAME_DEFAULT"
        )

    @pytest.mark.parametrize(
        ("entry_id", "version"),
        sorted(KNOWN_BAD_DISPLAY_NAME_DEFAULT_VERSIONS),
        ids=lambda v: str(v),
    )
    def test_the_known_bad_display_name_default_versions_are_still_bad(
        self, entry_id: str, version: str
    ) -> None:
        """A stale exclusion claims a gap that closed."""
        name_errors = self._name_rule()
        match = [m for eid, ver, m, _ in _shipped() if (eid, ver) == (entry_id, version)]
        assert match, f"{entry_id}@{version} is no longer shipped — delete its exclusion"
        offending = [
            variable["default"]
            for variable in self._display_name_defaults(match[0])
            if name_errors(str(variable["default"]))
        ]
        assert offending, (
            f"{entry_id}@{version} now defaults to a name POST /pipelines accepts — "
            "remove it from KNOWN_BAD_DISPLAY_NAME_DEFAULT_VERSIONS"
        )

    def test_the_shipped_defaults_need_no_rewriting_here(self) -> None:
        """The synth-time hyphenation is gone, and must not come back.

        ``platform_template_seeder.py`` used to do
        ``str(pipeline_default).replace(" ", "-")`` before handing the value to the
        hydration CR. That is why a defect in all ten shipped pipeline templates went
        unnoticed for so long: the one caller exercised on every deploy was the one
        caller that did not use the default as authored, so the manifests could be
        wrong indefinitely while the deploy stayed green.

        The manifests are fixed, so the rewrite is dead code — and dead code in this
        position is worse than none, because it would re-hide the next such defect.
        This asserts it stays deleted, and that the ledger it used to mask is empty.
        """
        seeder = (
            _REPO / "infra" / "constructs" / "domain" / "platform_template_seeder.py"
        ).read_text()
        # Code only. The comment there *names* the deleted rewrite so the next reader
        # knows why it must not return, and a naive substring check trips on that
        # prose — which is its own small lesson about grepping for behaviour.
        code = "\n".join(line for line in seeder.splitlines() if not line.lstrip().startswith("#"))
        assert 'replace(" ", "-")' not in code, (
            "the synth-time display-name rewrite is back. It hides illegal shipped "
            "defaults from every deploy while user imports keep failing on them."
        )
        assert not self.KNOWN_BAD_DISPLAY_NAME_DEFAULT, (
            "an entry was added to the ledger while the rewrite is gone — that entry "
            "is broken for BOTH deploy hydration and user import, not just the latter"
        )

    def test_the_hydration_pins_point_at_releases_the_route_accepts(self) -> None:
        """The versions the deploy hydrates must themselves be importable.

        Bumping ten manifests without moving the pins would leave the deploy on the
        old, illegal releases — green tests, broken deploy. This ties the two
        together: every ``(template_id, version)`` the deploy hydrates is read out of
        ``infra/constants`` and its default checked against the real PIPE_004 rule.
        """
        name_errors = self._name_rule()
        from tests._support.node_manifests import hydrated_pipelines

        # The hydrated set is derived from the manifests (R6); read the same derivation CDK does.
        pins = hydrated_pipelines()
        assert pins, "derivation produced no hydrated pipelines — this gate is blind"
        # `default-transcription-pipeline` is not pinned: it addresses its namespace as
        # `{{ref:schema.transcript.summary}}` and so can only be imported through the
        # `transcription-suite` package. Hydration instantiates one template with nobody
        # present and cannot resolve a cross-resource reference. The floor stays a
        # floor — it exists to catch the list being emptied or the regex going stale,
        # not to freeze the count.
        assert len(pins) >= 8, f"expected the shipped default pipelines, got {pins}"
        assert not any(entry_id == "default-transcription-pipeline" for entry_id, _ in pins), (
            "default-transcription-pipeline is pinned for hydration again. "
            "Its metadata node carries a cross-resource reference to the transcript "
            "schema, which only the transcription-suite package can rebind — a "
            "hydrated import would fail on the unresolved reference mid-deploy."
        )

        shipped = {(eid, ver): m for eid, ver, m, _ in _shipped()}
        for entry_id, version in pins:
            manifest = shipped.get((entry_id, version))
            assert manifest is not None, (
                f"the deploy hydrates {entry_id}@{version}, which is not shipped in "
                "extensions/templates/resources — the pin and the content disagree"
            )
            for variable in self._display_name_defaults(manifest):
                default = str(variable["default"])
                assert not name_errors(default), (
                    f"the deploy hydrates {entry_id}@{version}, whose "
                    f"{variable['name']} default {default!r} POST /pipelines refuses "
                    "with PIPE_004"
                )

    @pytest.mark.parametrize(("entry_id", "version"), sorted(KNOWN_BAD), ids=lambda v: str(v))
    def test_the_known_bad_pipelines_are_still_bad(self, entry_id: str, version: str) -> None:
        """A stale exclusion claims a gap that closed."""
        match = [(m, b) for eid, ver, m, b in _shipped() if (eid, ver) == (entry_id, version)]
        assert match, f"{entry_id}@{version} is no longer shipped — delete its exclusion"
        _manifest, body = match[0]
        nodes = self._node_dicts(body)
        catalog = self._catalog_node_types()

        broken = [
            n
            for n in nodes
            if (n.get("nodeType") or n.get("node_type") or n.get("type")) not in catalog
            or "instanceId" not in n
            and "instance_id" not in n
        ]
        assert broken, f"{entry_id}@{version} now looks importable — remove it from KNOWN_BAD"

    def test_at_least_one_pipeline_ships(self) -> None:
        """A parametrized gate over an empty list passes forever."""
        assert _SHIPPED_PIPELINES


def _camel(key: str) -> str:
    """snake_case -> camelCase, for accepting either wire casing."""
    head, *rest = key.split("_")
    return head + "".join(part.title() for part in rest)


# ---------------------------------------------------------------------------
# Agents and skills — validated against docs/api/agents.yaml
# ---------------------------------------------------------------------------


_AGENTS_SPEC = _REPO / "docs" / "api" / "agents.yaml"


def _agents_components() -> dict:
    """The ``components.schemas`` block of the normative Agents contract.

    Read straight from ``docs/api/agents.yaml`` rather than from a Pydantic model, so
    this gate tracks the contract itself. The change moved templates' agent and skill
    creation onto the agents API, and the destination request models are migrating to the agents API
    in the
    agents domain under the same plan — a gate keyed to those models would pass or fail
    on the sibling's in-flight state. The contract does not move under us.
    """
    assert _AGENTS_SPEC.is_file(), f"{_AGENTS_SPEC.relative_to(_REPO)} is missing"
    spec = yaml.safe_load(_AGENTS_SPEC.read_text(encoding="utf-8"))
    return spec["components"]["schemas"]


def _c1_validator(schema_name: str):
    """A Draft-2020-12 validator for one agents API component schema.

    The four agents API schemas this gate needs (``Agent``, ``AgentVersion``, ``Skill``,
    ``SkillVersion``) reference only sibling components under ``#/components/schemas/``
    (``OwnerScope``, ``PromptRef``). The validated schema therefore embeds the whole
    ``components`` block and points its root ``$ref`` at the target, so every internal
    ``#/components/schemas/{name}`` pointer resolves within the one document and no $ref
    is left dangling. The task's "resolve external $refs into contracts/" applies to the agents API
    components that point at ``../../contracts/*`` files — none of the four create-shape
    schemas here do, so there is nothing external to pull in for them.
    """
    from jsonschema import Draft202012Validator

    components = _agents_components()
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$ref": f"#/components/schemas/{schema_name}",
        "components": {"schemas": components},
    }
    return Draft202012Validator(schema)


def _c1_errors(validator, body: Any) -> list[str]:
    return [
        f"{'/'.join(str(p) for p in e.absolute_path)}: {e.message}"
        for e in sorted(validator.iter_errors(body), key=lambda e: list(e.absolute_path))
    ]


_SHIPPED_AGENTS = [
    pytest.param(entry_id, version, body, id=f"{entry_id}@{version}")
    for entry_id, version, manifest, body in _shipped()
    if manifest["metadata"]["kind"] == "agent"
]
_SHIPPED_SKILLS = [
    pytest.param(entry_id, version, body, id=f"{entry_id}@{version}")
    for entry_id, version, manifest, body in _shipped()
    if manifest["metadata"]["kind"] == "skill"
]


class TestShippedAgentAndSkillBodiesValidateAgainstC1:
    """Every shipped agent/skill body is an agents API create document.

    An agent body is authored flat: it creates an agents API ``Agent`` (``ownerScope`` +
    ``displayName``) and its first ``AgentVersion`` (``instructions`` +
    ``supportedModels`` + ``defaultModelProfileId``), which the import engine publishes
    and makes the default. A skill body creates an agents API ``Skill`` (``ownerScope`` +
    ``name``) and its first ``SkillVersion`` (``instructions``). So the SAME body is
    validated against both halves of its pair: the entity-create schema and the
    version-create schema, each of which the engine sends to a route the agents API defines.

    The schemas carry ``readOnly`` output fields (``id``, ``status``,
    ``defaultVersion``, ...) that a create body never carries; those are not required,
    so a body omitting them is valid. The schemas are not ``additionalProperties:
    false``, so the agent body's version fields do not fail the ``Agent`` half and the
    entity fields do not fail the ``AgentVersion`` half — the flat body legitimately
    satisfies both.
    """

    def test_there_is_shipped_agent_and_skill_content(self) -> None:
        """A parametrized gate over an empty list passes forever."""
        assert _SHIPPED_AGENTS, "no shipped agent content — this gate is blind"
        assert len(_SHIPPED_SKILLS) >= 2, "expected the two starter skills"

    @pytest.mark.parametrize(("entry_id", "version", "body"), _SHIPPED_AGENTS)
    def test_agent_bodies_validate_against_c1(self, entry_id: str, version: str, body: Any) -> None:
        """The agent body satisfies the agents API ``Agent`` (``ownerScope`` + ``displayName``)."""
        assert isinstance(body, dict), f"{entry_id}@{version}: agent body must be an object"
        errors = _c1_errors(_c1_validator("Agent"), body)
        assert errors == [], f"{entry_id}@{version} fails the agents API Agent: {errors}"

    @pytest.mark.parametrize(("entry_id", "version", "body"), _SHIPPED_AGENTS)
    def test_agent_versions_validate(self, entry_id: str, version: str, body: Any) -> None:
        """The same body satisfies the agents API ``AgentVersion`` (its first version's fields)."""
        assert isinstance(body, dict), f"{entry_id}@{version}: agent body must be an object"
        errors = _c1_errors(_c1_validator("AgentVersion"), body)
        assert errors == [], f"{entry_id}@{version} fails the agents API AgentVersion: {errors}"

    @pytest.mark.parametrize(("entry_id", "version", "body"), _SHIPPED_SKILLS)
    def test_skill_bodies_validate(self, entry_id: str, version: str, body: Any) -> None:
        """The skill body satisfies the agents API ``Skill`` (``ownerScope`` + ``name``)."""
        assert isinstance(body, dict), f"{entry_id}@{version}: skill body must be an object"
        errors = _c1_errors(_c1_validator("Skill"), body)
        assert errors == [], f"{entry_id}@{version} fails the agents API Skill: {errors}"

    @pytest.mark.parametrize(("entry_id", "version", "body"), _SHIPPED_SKILLS)
    def test_skill_versions_validate(self, entry_id: str, version: str, body: Any) -> None:
        """The same body satisfies the agents API ``SkillVersion`` (its first version's fields)."""
        assert isinstance(body, dict), f"{entry_id}@{version}: skill body must be an object"
        errors = _c1_errors(_c1_validator("SkillVersion"), body)
        assert errors == [], f"{entry_id}@{version} fails the agents API SkillVersion: {errors}"

    def test_the_c1_schemas_are_the_ones_this_gate_claims(self) -> None:
        """Guard the guard: a renamed or emptied agents API schema must fail loudly here,
        not silently validate every body against an absent constraint."""
        components = _agents_components()
        for name, required in (
            ("Agent", {"ownerScope", "displayName"}),
            ("AgentVersion", {"instructions", "supportedModels", "defaultModelProfileId"}),
            ("Skill", {"ownerScope", "name"}),
            ("SkillVersion", {"instructions"}),
        ):
            assert name in components, (
                f"the agents API schema {name} is gone from docs/api/agents.yaml"
            )
            assert required <= set(components[name].get("required", [])), (
                f"the agents API {name} no longer requires {sorted(required)} — this gate is checking "
                "a weaker shape than the contract"
            )
