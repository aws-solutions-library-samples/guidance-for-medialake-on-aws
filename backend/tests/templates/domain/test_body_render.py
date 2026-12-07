"""Rendering a published body into a destination payload — one implementation.

The load-bearing property of the whole update planner: the payload sent
months ago is recomputable today, because the artifact is immutable in both stores
and rendering is a pure function of (snapshot, variables, bindings, sibling ids).

That only holds while rendering is *one* function. If the import task and the
planner's base reconstruction were two implementations, the planner would compute
"tenant drift" that was really its own rendering difference — and then either refuse
a clean update or, worse, resolve a conflict that never existed. These tests pin
purity (same inputs ⇒ same bytes, no ambient reads) and the checksum gate.

Validates: base reconstruction + checksum verification
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.body_render import (
    ChecksumMismatchError,
    RenderInputs,
    body_checksum,
    render_destination_body,
    resolve_display_variables,
    verify_snapshot,
)
from templates.domain.errors import UnresolvedVariableError

_PIPELINE_BODY = json.dumps(
    {
        "nodes": [{"id": "n1", "name": "${pipeline_name}"}],
        "edges": [],
        "settings": {"auto_start": True},
        # Not in the accepted configuration subset — must be dropped, not forwarded.
        "somethingElse": "x",
    }
).encode()

_PROMPT_BODY = b"# Review\n\nAnswer in at most {{max_words}} words.\n"


def _inputs(**over) -> RenderInputs:
    base = {
        "resource_logical_id": "pipeline.review.main",
        "destination": "pipelines",
        "source_resource_id": "sports-review-main-pipeline",
        "resolved_version": "1.5.9",
        "resource_name": "Sports Review Main",
        "variables": {"pipeline_name": "my-review"},
        "declared_variables": [
            {"name": "pipeline_name", "substitute_into": "body"},
        ],
    }
    base.update(over)
    return RenderInputs(**base)


class TestChecksumGate:
    """Verified, not trusted.

    This was *claimed* by ``_build_create_body``'s docstring and not implemented —
    ``checksum_sha256`` was read from the catalog row and never compared.
    """

    def test_matching_bytes_pass(self) -> None:
        verify_snapshot(_PROMPT_BODY, body_checksum(_PROMPT_BODY), ref="r@1")

    def test_disagreeing_bytes_are_refused(self) -> None:
        with pytest.raises(ChecksumMismatchError) as exc:
            verify_snapshot(_PROMPT_BODY, body_checksum(b"something else"), ref="prompt@1.0.0")
        assert "prompt@1.0.0" in str(exc.value)
        assert "catalog row disagree" in str(exc.value)

    def test_an_absent_checksum_passes(self) -> None:
        """Deliberate asymmetry: no attestation is honest, a failing one is not.

        Releases seeded before the field existed carry none, and refusing those would
        make previously working content unimportable in order to enforce a check
        there is no data for.
        """
        verify_snapshot(_PROMPT_BODY, None, ref="r@1")
        verify_snapshot(_PROMPT_BODY, "", ref="r@1")

    def test_the_digest_is_over_raw_bytes_not_the_decoded_structure(self) -> None:
        """Hashing the decoded form would make the digest depend on the decoder.

        A JSON round-trip that reordered keys would then read as tampering.
        """
        reordered = json.dumps(json.loads(_PIPELINE_BODY), sort_keys=True).encode()
        assert reordered != _PIPELINE_BODY  # same structure, different bytes
        assert body_checksum(reordered) != body_checksum(_PIPELINE_BODY)

    def test_render_refuses_before_it_decodes(self) -> None:
        """Nothing is rendered from bytes whose provenance is unestablished.

        Order matters: a body that substituted first and verified second would have
        already produced the payload by the time it refused.

        The bytes are **deliberately malformed**. Passing valid JSON with a wrong checksum
        proves nothing about ordering — a decode-first implementation would decode it
        happily and raise the same ``ChecksumMismatchError`` a moment later, so the test
        passed either way. Malformed bytes make the two orders distinguishable: verify
        first and you get ``ChecksumMismatchError``, decode first and you get a JSON error
        instead, which fails this test.
        """
        with pytest.raises(ChecksumMismatchError):
            render_destination_body(
                b"{not json at all", _inputs(), expected_checksum=body_checksum(b"wrong")
            )


class TestPurity:
    """Same inputs, same bytes — the property that makes the past reconstructible."""

    def test_rendering_twice_gives_the_same_payload(self) -> None:
        first = render_destination_body(_PIPELINE_BODY, _inputs())
        second = render_destination_body(_PIPELINE_BODY, _inputs())
        assert first == second

    def test_nothing_is_read_from_the_environment(self) -> None:
        """No clock, no env var, no catalog lookup.

        The moment rendering reads ambient state the past stops being
        reconstructible, and the planner can offer nothing better than
        replace-or-nothing.
        """
        import inspect

        import templates.domain.body_render as module

        source = inspect.getsource(module)
        for forbidden in ("os.environ", "datetime.now", "utcnow", "time.time", "uuid"):
            assert forbidden not in source, forbidden

    def test_an_older_release_renders_its_own_payload_not_the_newer_one(self) -> None:
        """The same code against a different snapshot — this IS base reconstruction."""
        old = render_destination_body(_PIPELINE_BODY, _inputs())
        newer_body = json.dumps(
            {
                "nodes": [
                    {"id": "n1", "name": "${pipeline_name}"},
                    {"id": "n2", "name": "added-by-the-author"},
                ],
                "edges": [],
                "settings": {"auto_start": True},
            }
        ).encode()
        new = render_destination_body(newer_body, _inputs())
        assert len(old["configuration"]["nodes"]) == 1
        assert len(new["configuration"]["nodes"]) == 2
        # Everything the tenant supplied is identical across the two renders, which is
        # what makes the difference attributable to the AUTHOR.
        assert old["name"] == new["name"]


class TestDestinationShaping:
    def test_a_pipeline_carries_only_the_accepted_configuration_subset(self) -> None:
        payload = render_destination_body(_PIPELINE_BODY, _inputs())
        assert set(payload["configuration"]) == {"nodes", "edges", "settings"}
        assert "somethingElse" not in payload["configuration"]
        assert payload["templateId"] == "sports-review-main-pipeline"
        assert payload["templateVersion"] == "1.5.9"

    def test_a_text_body_travels_under_body(self) -> None:
        """A prompt authored as markdown has nowhere to carry destination fields."""
        payload = render_destination_body(
            _PROMPT_BODY,
            _inputs(
                destination="prompts",
                resource_logical_id="prompt.review.system",
                resource_name="Review System Prompt",
                name_field="name",
                variables={},
                declared_variables=[],
            ),
        )
        assert payload["name"] == "Review System Prompt"
        # The destination's OWN render syntax survives untouched.
        assert "{{max_words}}" in payload["body"]

    def test_the_display_name_field_is_destination_data_not_a_branch(self) -> None:
        """`displayName` for schemas, `name` for prompts — a spec row."""
        payload = render_destination_body(
            json.dumps({"name": "authoredMachineName"}).encode(),
            _inputs(
                destination="schemas",
                resource_logical_id="schema.review.output",
                name_field="displayName",
                resource_name="Review Output",
                variables={},
                declared_variables=[],
            ),
        )
        assert payload["displayName"] == "Review Output"
        # The authored machine name is the author's and is left alone.
        assert payload["name"] == "authoredMachineName"

    def test_the_injected_name_wins_over_an_authored_one(self) -> None:
        payload = render_destination_body(
            json.dumps({"name": "authored"}).encode(),
            _inputs(
                destination="agents",
                resource_logical_id="agent.review",
                resource_name="Review Agent",
                variables={},
                declared_variables=[],
            ),
        )
        assert payload["name"] == "Review Agent"

    @pytest.mark.parametrize(
        "chosen, expected",
        [
            ("Asset Triage", "asset-triage"),
            ("  Clip  Review (v2) ", "clip-review-v2"),
            ("Café crème", "caf-cr-me"),
            ("x" * 80, "x" * 64),
            ("!!!", "skill"),
        ],
    )
    def test_a_slug_destination_gets_a_valid_skill_name(self, chosen, expected) -> None:
        """Agent Skills names are lowercase slugs; the chosen display name becomes one."""
        payload = render_destination_body(
            json.dumps({"name": "authored", "instructions": "x"}).encode(),
            _inputs(
                destination="skills",
                resource_logical_id="skill.triage",
                resource_name=chosen,
                name_slug=True,
                variables={},
                declared_variables=[],
            ),
        )
        assert payload["name"] == expected


class TestDisplayNameVariables:
    """The two display-name sets are NOT the same set, and conflating them shipped.

    When the display name was taken as the first non-empty value over the *whole
    job's* display-name variables, every resource in a multi-resource package took
    whichever came first in dict order: the Sports Review pipeline was created with
    the prompt's ``prompt_display_name`` ("Review System Prompt"), which
    ``POST /pipelines`` rejects on the spaces (``PIPE_004``), and its own
    ``pipeline_name`` was never read. A one-resource package cannot show this, and
    every test package was one.
    """

    _DECLARED = [
        {
            "name": "prompt_display_name",
            "substitute_into": "display_name",
            "declared_by": ["prompt.review.system"],
        },
        {
            "name": "pipeline_name",
            "substitute_into": "display_name",
            "declared_by": ["pipeline.review.main"],
        },
    ]

    def test_a_resource_takes_only_the_name_it_declared(self) -> None:
        payload = render_destination_body(
            json.dumps({"nodes": [], "edges": [], "settings": {}}).encode(),
            _inputs(
                variables={
                    "prompt_display_name": "Review System Prompt",
                    "pipeline_name": "my-review",
                },
                declared_variables=self._DECLARED,
            ),
        )
        assert payload["name"] == "my-review"

    def test_every_display_name_variable_is_withheld_from_every_body(self) -> None:
        """A display-name variable belongs in no resource's body, not just its own."""
        display = resolve_display_variables(
            _inputs(
                variables={"prompt_display_name": "P", "pipeline_name": "L"},
                declared_variables=self._DECLARED,
            )
        )
        assert display.withheld == frozenset({"prompt_display_name", "pipeline_name"})
        assert set(display.mine) == {"pipeline_name"}

    def test_an_unscoped_declaration_applies_here_rather_than_being_dropped(self) -> None:
        """Dropping it would silently rename the resource to its logical id."""
        display = resolve_display_variables(
            _inputs(
                variables={"pipeline_name": "L"},
                declared_variables=[{"name": "pipeline_name", "substitute_into": "display_name"}],
            )
        )
        assert display.mine == {"pipeline_name": "L"}

    def test_a_declared_default_fills_a_gap_the_caller_left(self) -> None:
        payload = render_destination_body(
            _PIPELINE_BODY,
            _inputs(
                variables={},
                declared_variables=[
                    {
                        "name": "pipeline_name",
                        "substitute_into": "body",
                        "has_default": True,
                        "default": "defaulted",
                    }
                ],
            ),
        )
        assert payload["configuration"]["nodes"][0]["name"] == "defaulted"

    def test_the_fallback_chain_is_name_then_logical_id(self) -> None:
        payload = render_destination_body(
            json.dumps({"nodes": [], "edges": [], "settings": {}}).encode(),
            _inputs(resource_name="", variables={}, declared_variables=[]),
        )
        assert payload["name"] == "pipeline.review.main"


class TestUnresolvedTokens:
    def test_an_unresolved_variable_never_reaches_a_destination(self) -> None:
        """What a literal `${...}` would mean at a destination is undefined."""
        with pytest.raises(UnresolvedVariableError):
            render_destination_body(_PIPELINE_BODY, _inputs(variables={}, declared_variables=[]))

    def test_a_sibling_reference_is_rebound_to_the_minted_id(self) -> None:
        body = json.dumps(
            {
                "nodes": [{"id": "n", "promptRef": "{{ref:prompt.review.system}}"}],
                "edges": [],
                "settings": {},
            }
        ).encode()
        payload = render_destination_body(
            body,
            _inputs(
                variables={},
                declared_variables=[],
                sibling_runtime_ids={"prompt.review.system": "prm-123"},
            ),
        )
        assert payload["configuration"]["nodes"][0]["promptRef"] == "prm-123"


class TestPresetProvenanceSurvivesTheReduction:
    """Node-level preset provenance must reach the destination.

    This is the executed half of the cross-layer preset test; the other half lives
    in ``tests/pipelines/test_preset_provenance_cross_layer.py``. It is split
    because neither process can import the other side: the pipelines suite binds
    ``domain`` to the pipelines package, so ``body_render``'s
    ``from domain.bindings import ...`` fails there — the same flat-import collision
    that makes CI run one process per backend domain.

    The property is subtle enough to be worth pinning explicitly: provenance
    survives because the pipelines branch filters TOP-LEVEL keys and copies each
    node dict wholesale. It does not know these fields exist. A future change that
    started filtering *within* a node — a reasonable-looking tightening — would
    silently drop the lineage on every imported template, with nothing failing.
    """

    _BODY_WITH_PROVENANCE = json.dumps(
        {
            "nodes": [
                {
                    "instanceId": "n_001",
                    "nodeType": "mediaconvert-submit",
                    "alias": "transcode",
                    "category": "media_processing",
                    "executionPattern": "lambda",
                    "configuration": {"quality": 7, "outputs": [{"width": 1280}]},
                    "version": "2.2.0",
                    "sourcePresetId": "archive-4k-hevc",
                    "sourcePresetVersion": "1.0.0",
                    "sourcePresetOrigin": "system",
                },
                {
                    "instanceId": "n_002",
                    "nodeType": "mediaconvert-submit",
                    "alias": "proxy",
                    "category": "media_processing",
                    "executionPattern": "lambda",
                    "configuration": {},
                    "sourcePresetId": "my-proxy",
                    "sourcePresetRevision": 3,
                    "sourcePresetOrigin": "tenant",
                },
            ],
            "edges": [],
            "settings": {},
        }
    ).encode()

    def test_every_provenance_field_reaches_the_destination(self) -> None:
        payload = render_destination_body(
            self._BODY_WITH_PROVENANCE,
            _inputs(variables={}, declared_variables=[]),
        )

        nodes = {n["instanceId"]: n for n in payload["configuration"]["nodes"]}
        assert nodes["n_001"]["sourcePresetId"] == "archive-4k-hevc"
        assert nodes["n_001"]["sourcePresetVersion"] == "1.0.0"
        assert nodes["n_001"]["sourcePresetOrigin"] == "system"
        # The tenant plane carries a revision instead of a SemVer; a reduction that
        # forwarded only the fields it recognised would drop this one.
        assert nodes["n_002"]["sourcePresetRevision"] == 3
        assert nodes["n_002"]["sourcePresetOrigin"] == "tenant"

    def test_the_node_configuration_is_forwarded_verbatim(self) -> None:
        payload = render_destination_body(
            self._BODY_WITH_PROVENANCE,
            _inputs(variables={}, declared_variables=[]),
        )

        # Snapshot semantics: the importing tenant has never seen the preset, so
        # the bundled configuration IS the configuration.
        assert payload["configuration"]["nodes"][0]["configuration"] == {
            "quality": 7,
            "outputs": [{"width": 1280}],
        }

    def test_top_level_lineage_metadata_is_dropped(self) -> None:
        """Publish-time lineage must not reach the strict pipelines routes.

        The pipeline export emits ``preset_lineage`` beside ``configuration``
        precisely because this reduction drops it — ``NodeConfigRequest`` forbids
        extra keys, so anything that DID travel inside a node would 422 the import.
        """
        body = json.dumps(
            {
                "nodes": [],
                "edges": [],
                "settings": {},
                "preset_lineage": [{"preset_id": "archive-4k-hevc", "origin": "system"}],
            }
        ).encode()

        payload = render_destination_body(body, _inputs(variables={}, declared_variables=[]))

        assert "preset_lineage" not in payload
        assert "preset_lineage" not in payload["configuration"]
        assert set(payload["configuration"]) == {"nodes", "edges", "settings"}
