"""The agents and skills destinations drive the agents API's create→publish→activate sequence.

Templates' agent and skill creation onto the agents API
(`docs/api/agents.yaml`).
A flat shipped body is no longer one `POST /agents` / `POST /agents/skills`: the entity, its
first version, and the default-version pointer are three agents API resources, so the destination
makes three calls —

* agents:  ``POST /agents``                       (``Agent``)
           ``POST /agents/{id}/versions``          (``AgentVersion``, the seed hop)
           ``PUT  /agents/{id}/default-version``   (``DefaultVersion {version}``)
* skills:  ``POST /agents/skills``                 (``Skill``)
           ``POST /agents/skills/{id}/versions``   (``SkillVersion``, the seed hop)
           ``PATCH /agents/skills/{id}``           (``SkillPatch {defaultVersion}``)

This gate pins, for both kinds and against the normative agents API request schemas read straight
from the contract (never from the agents domain's in-flight models, ISPEC "Tests and docs
that change with it"):

* the method, path and body of every call in the sequence;
* the SPLIT of the flat body into the entity half and the version half, each validated
  against its own agents API schema — `Agent` vs `AgentVersion`, `Skill` vs `SkillVersion`;
* the ``Idempotency-Key`` header (``IdempotencyKey``) on every POST the routes
require,
  derived deterministically from the import id and resource version, and its absence on the
  idempotent-by-verb PUT/PATCH the routes do not declare it on;
* that the activation names the version the publish MINTED, read back from the publish
  response rather than guessed;
* that an UPDATE re-publishes a new version rather than mutating in place;
* that a failure of a later step leaves the import resumable — the runtime id is kept and
  the row is marked possibly-created, exactly as the schemas seed hop promises.

Agents/skills destination wiring.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from templates.infra.destinations import (
    DESTINATION_SPECS,
    Actor,
    DestinationClient,
    OutcomeKind,
    idempotency_key,
)

_REPO = Path(__file__).resolve().parents[4]
_AGENTS_SPEC = _REPO / "docs" / "api" / "agents.yaml"


# ---------------------------------------------------------------------------
# The agents API request-schema validation, read from the contract (not the agents domain)
# ---------------------------------------------------------------------------


def _c1_validator(schema_name: str):
    """A Draft-2020-12 validator for one agents API component schema from ``agents.yaml``.

    The create-shape schemas reference only sibling components (``OwnerScope``,
    ``PromptRef``), so the validated document embeds the whole ``components`` block and
    points its root ``$ref`` at the target — every ``#/components/schemas/{name}``
    pointer resolves inside the one document. Read from the contract so the gate tracks
    The agents API itself, not the agents domain's migrating Pydantic models.
    """
    from jsonschema import Draft202012Validator

    assert _AGENTS_SPEC.is_file(), f"{_AGENTS_SPEC} is missing"
    components = yaml.safe_load(_AGENTS_SPEC.read_text(encoding="utf-8"))["components"]["schemas"]
    return Draft202012Validator(
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$ref": f"#/components/schemas/{schema_name}",
            "components": {"schemas": components},
        }
    )


def _c1_errors(schema_name: str, body: Any) -> list[str]:
    validator = _c1_validator(schema_name)
    return [
        f"{'/'.join(str(p) for p in e.absolute_path)}: {e.message}"
        for e in sorted(validator.iter_errors(body), key=lambda e: list(e.absolute_path))
    ]


# ---------------------------------------------------------------------------
# A recording client: the real DestinationClient with _send stubbed
# ---------------------------------------------------------------------------


class _RecordingClient(DestinationClient):
    """The real client, with ``_send`` replaced by a scripted, recording transport.

    Stubbing ``_send`` is the point: the sequence, the body split and the headers all
    live between ``classify_create`` and the later requests — the seam a spec-shape
    assertion cannot see. The responses are scripted per path so the minted version
    flows from the publish response into the activation exactly as it does live.
    """

    def __init__(self, responses: dict[tuple[str, str], tuple[int, Any]]):
        super().__init__(endpoint="https://api.invalid")
        self._responses = responses
        self.calls: list[dict[str, Any]] = []

    def _send(self, method, path, *, actor, body, extra_headers=None):  # type: ignore[override]
        self.calls.append(
            {
                "method": method,
                "path": path,
                "body": body,
                "headers": dict(extra_headers or {}),
            }
        )
        status, payload = self._responses.get((method, path), (404, {"error": {"code": "none"}}))
        return status, payload, ""


_ACTOR = Actor.for_user("t-1", "u-1")

# A flat agent body in the shipped the agents API shape: Agent fields + AgentVersion fields.
_AGENT_BODY = {
    "ownerScope": "tenant",
    "displayName": "Sports Review Agent",
    "capabilities": [],
    "instructions": "You are a sports review assistant.",
    "supportedModels": {"rule": "all-active-chat-profiles"},
    "defaultModelProfileId": "mp-claude",
}

# A flat skill body: Skill fields + SkillVersion fields.
_SKILL_BODY = {
    "ownerScope": "tenant",
    "name": "asset-triage",
    "description": "Triage newly ingested assets. Use when the user asks what arrived recently.",
    "instructions": "You help users triage newly ingested media assets.",
    "requestedToolIds": [],
}


def _agent_responses(*, publish_status: int = 201) -> dict[tuple[str, str], tuple[int, Any]]:
    return {
        ("POST", "/agents"): (201, {"data": {"agentId": "ag-1"}}),
        ("POST", "/agents/ag-1/versions"): (publish_status, {"data": {"version": "1"}}),
        ("PUT", "/agents/ag-1/default-version"): (200, {"data": {"agentId": "ag-1"}}),
    }


def _skill_responses(*, publish_status: int = 201) -> dict[tuple[str, str], tuple[int, Any]]:
    return {
        ("POST", "/agents/skills"): (201, {"data": {"skillId": "sk-1"}}),
        ("POST", "/agents/skills/sk-1/versions"): (publish_status, {"data": {"version": "1"}}),
        ("PATCH", "/agents/skills/sk-1"): (200, {"data": {"skillId": "sk-1"}}),
    }


# ---------------------------------------------------------------------------
# Agents — the full create→publish→activate sequence
# ---------------------------------------------------------------------------


class TestAgentCreateSequence:
    def _run(self):
        client = _RecordingClient(_agent_responses())
        create = client.create(
            destination="agents",
            body=dict(_AGENT_BODY),
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="agent.a@2.0.0",
        )
        activate = client.activate(
            destination="agents",
            runtime_resource_id="ag-1",
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="agent.a@2.0.0",
            minted_version=create.minted_version,
        )
        return client, create, activate

    def test_create_then_publish_then_activate_in_that_order(self) -> None:
        client, create, activate = self._run()
        assert [(c["method"], c["path"]) for c in client.calls] == [
            ("POST", "/agents"),
            ("POST", "/agents/ag-1/versions"),
            ("PUT", "/agents/ag-1/default-version"),
        ]
        assert create.kind == OutcomeKind.CREATED.value
        assert create.runtime_resource_id == "ag-1"
        assert activate.kind == OutcomeKind.ACTIVATED.value

    def test_the_entity_half_is_an_Agent_and_the_version_half_an_AgentVersion(self) -> None:
        client, _, _ = self._run()
        create_body = client.calls[0]["body"]
        version_body = client.calls[1]["body"]
        # The split is exact: the version keys are NOT on the create body and the
        # create keys are NOT on the version body. Both agents API schemas tolerate siblings
        # (not additionalProperties:false), so the test asserts the SPLIT, not just
        # schema-validity — a body sent whole to each route would also validate.
        assert set(version_body) == {
            "instructions",
            "supportedModels",
            "defaultModelProfileId",
        }
        assert "instructions" not in create_body
        assert set(create_body) == {"ownerScope", "displayName", "capabilities"}
        assert _c1_errors("Agent", create_body) == []
        assert _c1_errors("AgentVersion", version_body) == []

    def test_the_default_version_names_the_version_the_publish_minted(self) -> None:
        client, create, _ = self._run()
        assert create.minted_version == "1"
        assert client.calls[2]["body"] == {"version": "1"}

    def test_the_idempotency_key_is_on_both_posts_and_derived_deterministically(self) -> None:
        client, _, _ = self._run()
        create_hdr = client.calls[0]["headers"]
        publish_hdr = client.calls[1]["headers"]
        # The agents API's header spelling is the bare `Idempotency-Key`, not `X-Idempotency-Key`.
        assert create_hdr["Idempotency-Key"] == idempotency_key("job", "agent.a@2.0.0")
        assert publish_hdr["Idempotency-Key"] == idempotency_key("job", "agent.a@2.0.0#seed")
        assert "X-Idempotency-Key" not in create_hdr
        # Stable across attempts (same (job, resource@version)) and distinct per hop.
        assert create_hdr["Idempotency-Key"] != publish_hdr["Idempotency-Key"]

    def test_the_default_version_put_sends_no_idempotency_key(self) -> None:
        """A PUT to a pointer is idempotent by verb and the agents API declares no `IdempotencyKey`
        on `PUT /agents/{id}/default-version`; sending one would be a header the route
        ignores. The key belongs on the POSTs that MINT, not the pointer write."""
        client, _, _ = self._run()
        assert client.calls[2]["method"] == "PUT"
        assert client.calls[2]["headers"] == {}


# ---------------------------------------------------------------------------
# Skills — the same sequence, PATCH to set the default
# ---------------------------------------------------------------------------


class TestSkillCreateSequence:
    def _run(self):
        client = _RecordingClient(_skill_responses())
        create = client.create(
            destination="skills",
            body=dict(_SKILL_BODY),
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="skill.a@2.0.0",
        )
        activate = client.activate(
            destination="skills",
            runtime_resource_id="sk-1",
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="skill.a@2.0.0",
            minted_version=create.minted_version,
        )
        return client, create, activate

    def test_create_then_publish_then_set_default_in_that_order(self) -> None:
        client, create, activate = self._run()
        assert [(c["method"], c["path"]) for c in client.calls] == [
            ("POST", "/agents/skills"),
            ("POST", "/agents/skills/sk-1/versions"),
            ("PATCH", "/agents/skills/sk-1"),
        ]
        assert create.kind == OutcomeKind.CREATED.value
        assert activate.kind == OutcomeKind.ACTIVATED.value

    def test_the_entity_half_is_a_Skill_and_the_version_half_a_SkillVersion(self) -> None:
        client, _, _ = self._run()
        create_body = client.calls[0]["body"]
        version_body = client.calls[1]["body"]
        # `requestedToolIds` is readOnly on `Skill` but writable on `SkillVersion`, so
        # it must ride on the version half — sending it to the create route is a 400.
        assert set(version_body) == {
            "description",
            "instructions",
            "requestedToolIds",
        }
        assert "instructions" not in create_body
        assert set(create_body) == {"ownerScope", "name"}
        assert _c1_errors("Skill", create_body) == []
        assert _c1_errors("SkillVersion", version_body) == []

    def test_the_default_is_set_to_the_version_the_publish_minted(self) -> None:
        client, create, _ = self._run()
        assert create.minted_version == "1"
        # SkillPatch carries the version under `defaultVersion`, not `version`.
        assert client.calls[2]["body"] == {"defaultVersion": "1"}

    def test_the_posts_carry_the_idempotency_key_and_the_patch_does_not(self) -> None:
        client, _, _ = self._run()
        assert client.calls[0]["headers"]["Idempotency-Key"] == idempotency_key(
            "job", "skill.a@2.0.0"
        )
        assert client.calls[1]["headers"]["Idempotency-Key"] == idempotency_key(
            "job", "skill.a@2.0.0#seed"
        )
        assert client.calls[2]["method"] == "PATCH"
        assert client.calls[2]["headers"] == {}


# ---------------------------------------------------------------------------
# Activation refuses, fail-closed, when no version was minted
# ---------------------------------------------------------------------------


class TestActivationNeedsAMintedVersion:
    @pytest.mark.parametrize("destination", ["agents", "skills"])
    def test_a_missing_minted_version_is_refused_not_sent_half_filled(
        self, destination: str
    ) -> None:
        """A default-version call with an empty version would set no default, or clear
        it, and report a live resource. Refused by name instead — the same fail-closed
        stance the schema publish takes on a `{version}` path."""
        client = _RecordingClient({})
        outcome = client.activate(
            destination=destination,
            runtime_resource_id="rt-1",
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="r",
            minted_version="",
        )
        assert outcome.kind == OutcomeKind.REFUSED.value
        assert outcome.code == "no_minted_version"
        # Nothing was sent: the pointer write never left the client.
        assert client.calls == []


# ---------------------------------------------------------------------------
# A failed publish (seed) leaves the import resumable
# ---------------------------------------------------------------------------


class TestAFailedPublishIsResumable:
    @pytest.mark.parametrize(
        ("destination", "create_path", "seed_path", "runtime_id"),
        [
            ("agents", "/agents", "/agents/ag-1/versions", "ag-1"),
            ("skills", "/agents/skills", "/agents/skills/sk-1/versions", "sk-1"),
        ],
    )
    def test_a_publish_failure_keeps_the_runtime_id_and_marks_possibly_created(
        self, destination: str, create_path: str, seed_path: str, runtime_id: str
    ) -> None:
        """The entity EXISTS after the create, so a retry cannot re-create it and the
        only way back is rollback. The seed-failure outcome is ``AMBIGUOUS`` — the one
        kind the import task records with ``possibly_created=True`` (retry excludes it,
        rollback includes it) — and it KEEPS the runtime id so rollback can address the
        half-made entity. This is the same resumability the schemas seed hop promises.
        """
        body = _AGENT_BODY if destination == "agents" else _SKILL_BODY
        responses = {
            (("POST", create_path)): (201, {"data": {f"{destination[:-1]}Id": runtime_id}}),
            (("POST", seed_path)): (422, {"error": {"code": "VALIDATION", "message": "bad"}}),
        }
        # The id field differs per kind; script it directly to be certain.
        responses[("POST", create_path)] = (
            201,
            {"data": {DESTINATION_SPECS[destination].id_fields[0]: runtime_id}},
        )
        client = _RecordingClient(responses)
        outcome = client.create(
            destination=destination,
            body=dict(body),
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="r@2.0.0",
        )
        assert outcome.kind == OutcomeKind.AMBIGUOUS.value
        assert outcome.code == "seed_failed"
        assert outcome.runtime_resource_id == runtime_id
        assert not outcome.retryable
        # The create ran, then the seed ran and failed — the activation never started.
        assert [(c["method"], c["path"]) for c in client.calls] == [
            ("POST", create_path),
            ("POST", seed_path),
        ]


# ---------------------------------------------------------------------------
# An update RE-PUBLISHES rather than mutating in place
# ---------------------------------------------------------------------------


class TestUpdateRepublishes:
    @pytest.mark.parametrize(
        ("destination", "versions_path", "activate_path", "activate_method", "version_field"),
        [
            ("agents", "/agents/ag-1/versions", "/agents/ag-1/default-version", "PUT", "version"),
            (
                "skills",
                "/agents/skills/sk-1/versions",
                "/agents/skills/sk-1",
                "PATCH",
                "defaultVersion",
            ),
        ],
    )
    def test_an_update_publishes_a_new_version_and_repoints_the_default(
        self,
        destination: str,
        versions_path: str,
        activate_path: str,
        activate_method: str,
        version_field: str,
    ) -> None:
        """The agents API: an agent/skill update is a REPUBLISH, not an in-place mutate.
        The update POSTs a new version to the SAME versions route creation used, and
        then re-points the default at the version it just minted. The prior version
        stays resolvable, which is what makes the update reversible — the whole reason
        it replaces today's in-place PATCH. The update body carries only the version
        keys (its agents API version schema forbids the entity keys).
        """
        runtime_id = "ag-1" if destination == "agents" else "sk-1"
        body = _AGENT_BODY if destination == "agents" else _SKILL_BODY
        client = _RecordingClient(
            {
                ("POST", versions_path): (201, {"data": {"version": "2"}}),
                (activate_method, activate_path): (200, {"data": {}}),
            }
        )
        update = client.update(
            destination=destination,
            runtime_resource_id=runtime_id,
            body=DESTINATION_SPECS[destination].update_body(dict(body)),
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="r@2.1.0",
        )
        assert update.kind == OutcomeKind.UPDATED.value
        assert update.minted_version == "2"
        # The update is a POST to the versions route — a new version, not a PATCH of
        # the entity.
        assert client.calls[0]["method"] == "POST"
        assert client.calls[0]["path"] == versions_path
        assert "instructions" in client.calls[0]["body"]
        assert "ownerScope" not in client.calls[0]["body"]
        assert (
            _c1_errors(
                "AgentVersion" if destination == "agents" else "SkillVersion",
                client.calls[0]["body"],
            )
            == []
        )

        activate = client.activate_after_update(
            destination=destination,
            runtime_resource_id=runtime_id,
            actor=_ACTOR,
            job_id="job",
            resource_logical_id="r@2.1.0",
            minted_version=update.minted_version,
        )
        assert activate.kind == OutcomeKind.ACTIVATED.value
        assert client.calls[1]["method"] == activate_method
        assert client.calls[1]["path"] == activate_path
        # The re-point names the version the update minted, under the kind's own key.
        assert client.calls[1]["body"][version_field] == "2"
