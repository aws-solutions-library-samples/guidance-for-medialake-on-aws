"""The middleware resolves a node's declared subject before the handler runs.

This is the keystone of the asset-reference refactor and the part that was, until
these tests, entirely unexercised: `consumes` existed in the manifest schema, the
compiler stamped it into the ASL, the accessor could resolve it, and
`{{subject.*}}` could be substituted — but nothing asserted the decorator joined
those four things up. Every individual piece had its own green tests.

What is being pinned here:

* A node that declares `consumes` gets `ctx.subject` populated, so its handler
  never asks where the bytes are.
* A node that declares NOTHING is untouched — this is what makes the migration
  incremental rather than a flag day for 109 manifests.
* A declared-but-unsatisfiable subject FAILS THE RUN, naming the node, the asset
  and the accepts list. It does not hand the handler an empty subject, which is
  how a pipeline used to report success having processed nothing.
* `ctx.subject_asset_ids` reflects the run's subject for every node, not just the
  entry nodes the trigger worker seeded an input.json for.
"""

from __future__ import annotations

from typing import Any, ClassVar
from unittest.mock import patch

import pytest
from medialake_node_core.assets import (
    ResolvedComponent,
    ResolvedSubject,
    SubjectArchivedError,
    SubjectUnresolvedError,
)
from node_middleware import (
    NodeContext,
    NodeInput,
    NodePermanentError,
    node_handler,
)

from .conftest import seed_input

ASSET = "asset-subject-1"


def _subject(*, purpose: str = "proxy/viewing") -> ResolvedSubject:
    return ResolvedSubject(
        asset_id=ASSET,
        representation_id="rep-1",
        purpose=purpose,
        purpose_requested=["proxy/viewing", "source/original"],
        structure="single_file",
        components=[
            ResolvedComponent(
                component_id="comp-1",
                role="primary",
                kind="video",
                uri="s3://bucket/proxy.mp4",
            )
        ],
        primary_component_id="comp-1",
    )


@pytest.fixture()
def subject_event(base_event: dict[str, Any]) -> dict[str, Any]:
    """A base event whose run HAS a subject and whose node DECLARES it."""
    base_event["context"]["subject_assets"] = [{"assetId": ASSET}]
    base_event["context"]["consumes"] = {
        "subject": "required",
        "accepts": ["proxy/viewing", "source/original"],
        "components": "primary",
    }
    return base_event


class TestDeclaredSubjectIsResolved:
    def test_handler_receives_a_resolved_subject(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            seen["ids"] = ctx.subject_asset_ids
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ) as resolve:
            execute(subject_event, lambda_context)

        resolve.assert_called_once_with(
            ASSET,
            accepts=["proxy/viewing", "source/original"],
            components="primary",
            constraints=None,
        )
        assert seen["subject"].representation_id == "rep-1"
        assert seen["subject"].primary().uri == "s3://bucket/proxy.mp4"
        assert seen["ids"] == [ASSET]

    def test_constraints_are_passed_through(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["consumes"]["constraints"] = {"maxHeight": 1080}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ) as resolve:
            execute(subject_event, lambda_context)

        assert resolve.call_args.kwargs["constraints"] == {"maxHeight": 1080}

    def test_components_all_is_honoured(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["consumes"]["components"] = "all"

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ) as resolve:
            execute(subject_event, lambda_context)

        assert resolve.call_args.kwargs["components"] == "all"


class TestUndeclaredNodesAreUntouched:
    """The migration is incremental: a node declaring nothing behaves as before."""

    def test_no_consumes_means_no_resolve_call(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["subject_assets"] = [{"assetId": ASSET}]
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            seen["ids"] = ctx.subject_asset_ids
            return {}

        with patch("medialake_node_core.assets.AssetAccessor.resolve_subject") as resolve:
            execute(base_event, lambda_context)

        resolve.assert_not_called()
        assert seen["subject"] is None
        # The IDS are still there. A node can act on the subject's IDENTITY
        # (spawning a child run on it) without resolving its bytes.
        assert seen["ids"] == [ASSET]

    def test_subject_none_means_no_resolve_call(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["subject_assets"] = [{"assetId": ASSET}]
        base_event["context"]["consumes"] = {"subject": "none"}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        with patch("medialake_node_core.assets.AssetAccessor.resolve_subject") as resolve:
            execute(base_event, lambda_context)

        resolve.assert_not_called()

    def test_a_subjectless_run_is_fine_for_an_undeclared_node(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        """A schedule trigger acts on no asset; a send-email node does not care."""
        seed_input(s3_client)
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["ids"] = ctx.subject_asset_ids
            return {}

        execute(base_event, lambda_context)
        assert seen["ids"] == []


class TestDeclaredButUnsatisfiableFailsTheRun:
    """The whole point: a node that cannot get what it declared does NOT proceed."""

    def test_no_subject_on_the_run_fails_and_names_the_node(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["consumes"] = {
            "subject": "required",
            "accepts": ["proxy/viewing"],
        }
        # No subject_assets at all — e.g. an asset-consuming node wired behind a
        # schedule trigger.

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run without its declared subject")

        with pytest.raises(NodePermanentError) as exc:
            execute(base_event, lambda_context)

        message = str(exc.value)
        assert "send-email" in message, "the failure must name the node"
        assert "no subject asset" in message
        assert "envelope" in message, "and point at where a subject comes from"

    @pytest.mark.parametrize(
        "error",
        [
            SubjectUnresolvedError("nothing matched", asset_id=ASSET, accepts=["proxy/viewing"]),
            SubjectArchivedError("in glacier", asset_id=ASSET, accepts=["proxy/viewing"]),
        ],
    )
    def test_a_refused_resolve_fails_and_names_what_was_asked_for(
        self,
        s3_client: Any,
        subject_event: dict[str, Any],
        lambda_context,
        error: Exception,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run when its subject is unavailable")

        with (
            patch(
                "medialake_node_core.assets.AssetAccessor.resolve_subject",
                side_effect=error,
            ),
            pytest.raises(NodePermanentError) as exc,
        ):
            execute(subject_event, lambda_context)

        message = str(exc.value)
        assert ASSET in message
        assert "proxy/viewing" in message
        # The typed error's class name survives into the message, so a reader
        # learns WHICH refusal it was rather than "unavailable".
        assert type(error).__name__ in message


class TestOptionalSubject:
    """``optional`` means "use it if you can get it" — never a failure.

    ``document-proxy`` is why this exists: behind ``office-to-pdf`` it renders the
    intermediate PDF that step just produced, and the asset that PDF belongs to has
    no PDF representation of its own. Declaring it ``required`` would refuse a
    perfectly valid office chain.
    """

    def test_optional_with_no_subject_on_the_run_proceeds(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["consumes"] = {
            "subject": "optional",
            "accepts": ["source/original"],
        }
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            return {}

        execute(base_event, lambda_context)
        assert seen["subject"] is None

    def test_optional_swallows_a_refusal_and_proceeds(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["consumes"]["subject"] = "optional"
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            side_effect=SubjectUnresolvedError(
                "no such representation", asset_id=ASSET, accepts=["source/original"]
            ),
        ):
            execute(subject_event, lambda_context)

        assert seen["subject"] is None, "an optional refusal must not fail the run"

    def test_optional_still_uses_the_subject_when_it_resolves(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["consumes"]["subject"] = "optional"
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ):
            execute(subject_event, lambda_context)

        assert seen["subject"].representation_id == "rep-1"


class TestUnknownSubjectModesAreNotSilentlyRequired:
    def test_an_unrecognised_mode_is_not_treated_as_required(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        """Only required/optional/none exist. An unknown value must not fail the run.

        An earlier draft of the middleware handled a ``"many"`` mode the schema never
        had. A typo, or a value added to the schema before the middleware learns it,
        must not be treated as ``required`` — that would fail runs over a declaration
        nothing validates yet.

        Asserted through a REFUSED resolve, because that is where required and
        not-required actually differ: a successful resolve looks identical either way,
        so the previous version of this test proved nothing.
        """
        seed_input(s3_client)
        subject_event["context"]["consumes"]["subject"] = "sometimes"
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            side_effect=SubjectUnresolvedError(
                "nothing matched", asset_id=ASSET, accepts=["proxy/viewing"]
            ),
        ):
            execute(subject_event, lambda_context)

        assert seen["subject"] is None, "an unknown mode must degrade to optional, not fail"

    def test_an_unrecognised_mode_still_uses_a_subject_it_can_resolve(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["consumes"]["subject"] = "sometimes"
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ):
            execute(subject_event, lambda_context)

        assert seen["subject"] is not None


class TestMultipleSubjectsAreRefusedNotSilentlyDropped:
    """One execution, several subjects, and a node that consumes one.

    A manual trigger accepts ``assetIds`` (plural), so this shape is reachable from
    the API today. ``SubjectRequirement`` is ``required|optional|none`` — there is no
    declaration meaning "I handle many" — so a declaring node consumes exactly one.

    Taking ``[0]`` and dropping the rest was the original behaviour and it is the
    exact failure this refactor exists to remove: the node processes one asset, every
    downstream step succeeds, and the run reports success having silently ignored the
    others. Nothing anywhere would have surfaced that.
    """

    @pytest.mark.parametrize("mode", ["required", "optional"])
    def test_more_than_one_subject_is_refused(
        self,
        s3_client: Any,
        subject_event: dict[str, Any],
        lambda_context,
        mode: str,
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["consumes"]["subject"] = mode
        subject_event["context"]["subject_assets"] = [
            {"assetId": "a-1"},
            {"assetId": "a-2"},
            {"assetId": "a-3"},
        ]

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run on an ambiguous multi-subject run")

        with (
            patch("medialake_node_core.assets.AssetAccessor.resolve_subject") as resolve,
            pytest.raises(NodePermanentError) as exc,
        ):
            execute(subject_event, lambda_context)

        resolve.assert_not_called()
        message = str(exc.value)
        # Every dropped id must be named, or an operator cannot tell what was missed.
        for asset in ("a-1", "a-2", "a-3"):
            assert asset in message
        assert "3" in message
        assert "one execution per asset" in message

    def test_exactly_one_subject_still_resolves(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        """The guard must not disturb the single-subject path, which is everything else."""
        seed_input(s3_client)
        subject_event["context"]["subject_assets"] = [{"assetId": ASSET}]
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ):
            execute(subject_event, lambda_context)

        assert seen["subject"] is not None

    def test_an_undeclared_node_still_sees_every_subject_id(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        """The refusal is about RESOLVING, not about the ids.

        A node that deliberately handles several subjects declares nothing and reads
        ``ctx.subject_asset_ids`` itself, so it must still receive all of them.
        """
        seed_input(s3_client)
        base_event["context"]["subject_assets"] = [{"assetId": "a-1"}, {"assetId": "a-2"}]
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["ids"] = ctx.subject_asset_ids
            return {}

        execute(base_event, lambda_context)
        assert seen["ids"] == ["a-1", "a-2"]


class TestSubjectRefsInConfig:
    def test_subject_url_substitutes_into_config(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["config"] = {"source": "{{subject.uri}}"}
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["config"] = ctx.config
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ):
            execute(subject_event, lambda_context)

        assert seen["config"]["source"] == "s3://bucket/proxy.mp4"

    def test_a_subject_ref_with_no_subject_fails(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        """Authored to act on an asset, launched without one — fail, don't pass through."""
        seed_input(s3_client)
        base_event["context"]["config"] = {"source": "{{subject.uri}}"}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not receive a literal {{subject.uri}}")

        with pytest.raises(NodePermanentError) as exc:
            execute(base_event, lambda_context)

        assert "Could not resolve node config references" in str(exc.value)


class TestPrevIsRefusedEvenWithNoAliases:
    """The `{{prev.*}}` refusal must not depend on the graph having aliases.

    Both runtimes skipped the variable resolver entirely when `aliases` was empty —
    and that resolver is what refuses `{{prev.*}}`. So in a graph with no aliases a
    stale `{{prev.*}}` reference reached the handler as the literal string
    `"{{prev.output.x}}"`, reinstating in one code path exactly the silent
    passthrough this refactor exists to remove.
    """

    def test_prev_ref_is_refused_with_an_empty_alias_map(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["aliases"] = {}
        base_event["context"]["config"] = {"source": "{{prev.output.proxy.uri}}"}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not receive a literal {{prev.*}}")

        with pytest.raises(NodePermanentError) as exc:
            execute(base_event, lambda_context)

        assert "Could not resolve node config references" in str(exc.value)

    def test_prev_ref_is_refused_with_no_alias_key_at_all(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        base_event["context"].pop("aliases", None)
        base_event["context"]["config"] = {"cmd": "ffmpeg -i {{prev.output.uri}} out.mp4"}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not receive a literal {{prev.*}}")

        with pytest.raises(NodePermanentError):
            execute(base_event, lambda_context)

    def test_a_config_with_no_references_is_untouched_when_aliases_are_empty(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        """Running the resolver unconditionally must not disturb an ordinary config."""
        seed_input(s3_client)
        base_event["context"]["aliases"] = {}
        base_event["context"]["config"] = {"recipients": ["user@example.com"], "n": 3}
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["config"] = ctx.config
            return {}

        execute(base_event, lambda_context)
        assert seen["config"] == {"recipients": ["user@example.com"], "n": 3}


class TestTheSubjectIsConsumedLineage:
    """The run's own asset is the input a subject-declaring node reads; before this,
    ``consumed`` carried only ``{{assets.*}}`` references, so it never reached the
    lineage graph."""

    def test_completed_event_records_the_subject_representation(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        published: list[Any] = []

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        with (
            patch(
                "medialake_node_core.assets.AssetAccessor.resolve_subject",
                return_value=_subject(),
            ),
            patch(
                "node_middleware.decorator._publish_lineage_event",
                side_effect=lambda _ctx, event: published.append(event),
            ),
        ):
            execute(subject_event, lambda_context)

        [completed] = [e for e in published if type(e).__name__ == "NodeRunCompleted"]
        assert completed.consumed == [
            {"kind": "representation", "id": "rep-1", "asset_id": ASSET, "purpose": "proxy/viewing"}
        ]


class TestAssetSegmentSubject:
    """An asset-segment subject resolves to the OWNING asset's
    representation, and carries its extent, provenance and start-time lane pins."""

    _SEGMENT = {
        "kind": "asset_segment",
        "assetId": ASSET,
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 2, "rate": 1},
                "duration": {"value": 3, "rate": 1},
            },
        },
        "provenance": [{"namespace": "transcript", "version": 4, "rowId": "row-7"}],
        "metadata": {"versions": {"transcript": 4, "shots": 2}},
    }

    def test_the_segment_reaches_the_handler_and_its_config(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        subject_event["context"]["subject_assets"] = [self._SEGMENT]
        subject_event["context"]["config"] = {
            "trim": "-ss {{subject.segment.startMs}}ms -t {{subject.segment.durationMs}}ms",
            "pins": "{{subject.pinnedVersions}}",
        }
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["subject"] = ctx.subject
            seen["ids"] = ctx.subject_asset_ids
            seen["inputs"] = ctx.subject_inputs
            seen["config"] = ctx.config
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ) as resolve:
            execute(subject_event, lambda_context)

        resolve.assert_called_once()
        assert resolve.call_args[0][0] == ASSET, "the owning asset is what resolves"
        subject = seen["subject"]
        assert subject.segment == self._SEGMENT["extent"]
        assert subject.segment_window_ms() == (2000, 5000)
        assert subject.provenance == self._SEGMENT["provenance"]
        assert subject.pinned_versions == {"transcript": 4, "shots": 2}
        assert seen["ids"] == [ASSET]
        assert seen["inputs"] == [self._SEGMENT]
        assert seen["config"]["trim"] == "-ss 2000ms -t 3000ms"
        assert seen["config"]["pins"] == {"transcript": 4, "shots": 2}

    def test_an_entity_subject_is_not_an_asset_id(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["subject_assets"] = [{"kind": "entity", "entityId": "e-1"}]
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["ids"] = ctx.subject_asset_ids
            seen["inputs"] = ctx.subject_inputs
            return {}

        execute(base_event, lambda_context)
        assert seen["ids"] == []
        assert seen["inputs"] == [{"kind": "entity", "entityId": "e-1"}]


class TestTheRunReadsTheVersionItWasStartedFor:
    """A pinned subject resolves its pinned version.
    """

    PIN: ClassVar[dict[str, Any]] = {"representationId": "rep-src", "versionId": "v2"}

    def _pinned(self, subject_event: dict[str, Any]) -> dict[str, Any]:
        subject_event["context"]["subject_assets"] = [
            {"kind": "asset", "assetId": ASSET, "metadata": {"representation": dict(self.PIN)}}
        ]
        return subject_event

    def test_the_pin_reaches_resolve_and_the_accessor(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["pin"] = ctx.subject.source_pin
            seen["accessor_pin"] = ctx.assets.source_pin
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ) as resolve:
            execute(self._pinned(subject_event), lambda_context)

        assert resolve.call_args.kwargs["constraints"] == {"sourcePin": self.PIN}
        assert seen == {"pin": self.PIN, "accessor_pin": self.PIN}

    def test_a_node_can_opt_out_with_pin_false(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        self._pinned(subject_event)["context"]["consumes"]["pin"] = False

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ) as resolve:
            execute(subject_event, lambda_context)

        assert resolve.call_args.kwargs["constraints"] is None

    def test_an_unpinned_run_resolves_as_before(
        self, s3_client: Any, subject_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            return_value=_subject(),
        ) as resolve:
            execute(subject_event, lambda_context)

        assert resolve.call_args.kwargs["constraints"] is None


class TestAnUndeclaredNodeStillReadsThePinnedVersion:
    """A node that resolves the source itself reads the run's version.

    Found on a test deployment: representation-register declares no subject and resolves
    ``source/original`` itself, so a run started for v1 registered its proxy as derived
    from whatever version was current when it ran.
    """

    PIN: ClassVar[dict[str, Any]] = {"representationId": "rep-src", "versionId": "v1"}

    def _event(self, base_event: dict[str, Any], **consumes: Any) -> dict[str, Any]:
        base_event["context"]["subject_assets"] = [
            {"kind": "asset", "assetId": ASSET, "metadata": {"representation": dict(self.PIN)}}
        ]
        if consumes:
            base_event["context"]["consumes"] = consumes
        return base_event

    @staticmethod
    def _accessor_posts(event: dict[str, Any], lambda_context, call) -> list[dict[str, Any]]:
        """Run a node whose handler calls ``call(ctx)``; return the resolve bodies it posted."""
        bodies: list[dict[str, Any]] = []

        class _Resp:
            status_code = 200

            @staticmethod
            def json() -> dict[str, Any]:
                return {"data": {"representationId": "rep-src", "versionId": "v1"}}

        class _Http:
            def post(self, url: str, json: dict[str, Any]) -> _Resp:
                bodies.append(json)
                return _Resp()

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.assets._http_client = _Http()
            ctx.assets._asset_service_url = "https://assets.example"
            call(ctx)
            return {}

        execute(event, lambda_context)
        return bodies

    def test_its_own_resolve_carries_the_run_pin(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        bodies = self._accessor_posts(
            self._event(base_event),
            lambda_context,
            lambda ctx: ctx.assets.resolve_subject(ASSET, accepts=["source/original"]),
        )
        assert bodies[0]["constraints"] == {"sourcePin": self.PIN}

    def test_an_exact_version_the_node_asks_for_wins(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        exact = {"representationId": "rep-src", "representationVersionId": "v9"}
        bodies = self._accessor_posts(
            self._event(base_event),
            lambda_context,
            lambda ctx: ctx.assets.resolve_subject(
                ASSET, accepts=["source/original"], constraints=dict(exact)
            ),
        )
        assert bodies[0]["constraints"] == exact

    def test_another_asset_is_not_pinned(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        bodies = self._accessor_posts(
            self._event(base_event),
            lambda_context,
            lambda ctx: ctx.assets.resolve_subject("other-asset", accepts=["source/original"]),
        )
        assert "constraints" not in bodies[0]

    def test_pin_false_opts_out(
        self, s3_client: Any, base_event: dict[str, Any], lambda_context
    ) -> None:
        seed_input(s3_client)
        bodies = self._accessor_posts(
            self._event(base_event, subject="none", pin=False),
            lambda_context,
            lambda ctx: ctx.assets.resolve_subject(ASSET, accepts=["source/original"]),
        )
        assert "constraints" not in bodies[0]
