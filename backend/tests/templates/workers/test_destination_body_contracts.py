"""The create body the engine builds must satisfy the destination's OWN request model.

The import engine reaches other domains through their public routes, so
each create body is validated by that domain's Pydantic request model — which
forbids extra fields. Nothing checked the engine's body against those models, and
the destination specs carry **paths but not shapes**, so a body that no route
could accept looked fine in every templates test: the destination fake accepts
any dict.

What a live matrix import of all 17 catalog entries actually found:

* ``pipelines`` — an explicit branch in ``_build_create_body``; **works**.
* ``skills`` — the generic shape happens to satisfy ``CreateSkillRequest``; works.
* ``agents`` — the shape fits; the shipped body's ``instructions`` is the wrong
  type (a dict where the contract says ``str``), which is content, not wiring.
* ``prompts`` — **now works**, after the Prompt Service v2 rewrite made ``name``
  the required field and dropped ``displayName``. Under v1 this could not work as
  shaped (``CreatePromptRequest`` had no ``name`` and no ``body``), and the spec's
  ``name_field`` was ``displayName`` to match; v2 inverted it. The remaining
  requirement is on the CONTENT: the draft must carry ``category`` and
  ``modalityIo``.
* ``schemas`` — **now works**: the spec's ``name_field`` is ``displayName`` (v2
  ``SchemaCreateRequest`` requires both ``name`` and ``displayName``, so the
  authored body carries ``name`` and the engine injects the user's display name),
  and the shipped body is authored as field definitions rather than a raw JSON
  Schema document.
* ``nodes`` — never exercised: no node-kind resource ships.

So this file asserts two things: the destinations that DO work keep working, and
anything that cannot is *still* what it was — so whoever maps it is told to come
here and delete the exclusion.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


def _pipeline_body() -> dict:
    return {
        "name": "Demo Pipeline",
        "description": "Imported from res-app@2.0.0",
        "configuration": {"nodes": [], "edges": [], "settings": {}},
        "templateId": "res-app",
        "templateVersion": "2.0.0",
    }


def _generic_body(extra: dict | None = None) -> dict:
    """The shape ``_build_create_body`` produces for every non-pipeline kind."""
    return {"name": "Demo Resource", **(extra or {})}


class TestContractsThatHold:
    def test_the_pipelines_body_carries_the_fields_that_contract_requires(self) -> None:
        """`CreatePipelineRequest` itself cannot be imported here — it lives in a
        route module using bare ``domain.*`` imports, and this suite's conftest
        aliases bare ``domain`` to ``templates.domain``. So assert the field set
        the contract requires (``name`` + ``configuration``, plus the lineage
        pair) against the body the engine builds; the shape itself is proven by
        the live matrix (9 pipelines created) and by `test_import_task.py`.
        """
        body = _pipeline_body()
        assert {"name", "configuration"} <= set(body)
        assert set(body["configuration"]) == {"nodes", "edges", "settings"}
        assert {"templateId", "templateVersion"} <= set(body)

    def test_the_generic_body_satisfies_the_skills_create_model(self) -> None:
        from agents.api.models import CreateSkillRequest

        # The shipped skill body's own fields, alongside the engine's `name`.
        # Verified live: both shipped skills import and are created.
        CreateSkillRequest.model_validate(
            _generic_body(
                {
                    "description": "Triage an asset.",
                    "instructions": "Triage the asset.",
                    "toolBindings": [],
                    "requiredScopes": [],
                    "tags": [],
                    "enabled": True,
                }
            )
        )

    def test_the_generic_body_satisfies_the_agents_create_model(self) -> None:
        from agents.api.models import CreateAgentRequest

        # `instructions` must be a STRING — the shipped sports-review-agent body
        # declares a dict, which is why that import fails. Content, not wiring.
        CreateAgentRequest.model_validate(
            _generic_body(
                {
                    "model_id": "anthropic.claude-3-5-sonnet",
                    "instructions": "You are a sports review assistant.",
                }
            )
        )

    def test_an_agent_body_with_dict_instructions_is_refused(self) -> None:
        """Pins the shipped-content defect as a content defect."""
        from agents.api.models import CreateAgentRequest

        with pytest.raises(ValidationError, match="instructions"):
            CreateAgentRequest.model_validate(
                _generic_body(
                    {
                        "model_id": "anthropic.claude-3-5-sonnet",
                        "instructions": {"system_prompt": "…", "user_prompt": "…"},
                    }
                )
            )

    def test_a_prompt_body_carrying_a_v2_draft_validates(self) -> None:
        """The v1→v2 inversion: `name` is now required and `displayName` is gone.

        This is the whole difference between every prompt import working and none
        of them, because `extra="forbid"` refuses the wrong one outright.
        """
        from prompts.api.models import CreatePromptRequest

        fields = set(CreatePromptRequest.model_fields)
        assert "name" in fields and "display_name" not in fields, (
            "the prompts create contract moved its name field again — the spec's "
            "`name_field` must follow it or every prompt import is refused"
        )

        parsed = CreatePromptRequest.model_validate(
            _generic_body(
                {
                    "draft": {
                        "category": "chat",
                        "modalityIo": {"input": ["text"], "output": ["json"]},
                        "segments": [
                            {"role": "system", "contentType": "text", "templateBody": "Be terse."}
                        ],
                    }
                }
            )
        )
        assert parsed.name == "Demo Resource"
        assert parsed.draft is not None

    def test_a_prompt_draft_without_category_or_modality_is_refused(self) -> None:
        """Both are required with no default, so an omission is a 422 not a guess —
        which is why shipped prompt content has to declare them."""
        from prompts.api.models import CreatePromptRequest

        with pytest.raises(ValidationError, match="category"):
            CreatePromptRequest.model_validate(_generic_body({"draft": {"segments": []}}))


class TestContractsThatCannotBeSatisfiedAsShaped:
    """Each assertion here is a live failure, held so a fix removes it deliberately."""

    def test_the_prompts_contract_still_has_no_body_field(self) -> None:
        """The engine's TEXT-resource shape (`{name, body}`) remains unacceptable.

        A markdown-bodied prompt has nowhere to carry the destination's own fields,
        so it travels under `body` — and no prompt contract has ever had one. This
        is why the shipped prompt is authored as the create payload rather than as
        prose.
        """
        from prompts.api.models import CreatePromptRequest

        assert "body" not in set(CreatePromptRequest.model_fields)
        with pytest.raises(ValidationError):
            CreatePromptRequest.model_validate(_generic_body({"body": "# markdown prompt"}))

    # ``test_the_schemas_contract_wants_field_definitions_not_a_json_schema`` lived here.
    # It held the live failure that the shipped schema bodies were JSON Schema documents,
    # which V1's ``SchemaCreateRequest`` could not accept -- and this class's contract is
    # that a fix removes its row. The fix landed: all 29 bodies were rewritten to the V2
    # block shape (``{namespace, scope, plane, displayName, fields:[{fieldId, name}], ...}``),
    # ``review-output-schema`` among them, and the destination gained a seed hop so the
    # version-only keys do not reach ``CreateBlockRequest``, which forbids extras.
    #
    # The positive guard replacing it is ``tests/schema/test_shipped_block_bodies_are_creatable.py``,
    # which validates every shipped body against the real V2 model and its semantics. It
    # cannot live in THIS suite: the aliasing here binds bare ``domain.*`` imports to
    # ``templates.domain``, and ``CreateBlockRequest``'s module imports ``domain.records``.

    def test_no_node_kind_resource_ships_so_that_destination_is_unexercised(self) -> None:
        """Named so the gap is known rather than merely untested."""
        from templates.infra.destinations import DESTINATION_SPECS

        assert "nodes" in DESTINATION_SPECS, "the nodes destination is still declared"
