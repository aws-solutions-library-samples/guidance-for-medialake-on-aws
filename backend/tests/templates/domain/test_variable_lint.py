"""Publish-time variable lint.

The interesting cases are the two the lint got wrong on first contact with the real
shipped library: a variable consumed by the **destination's own** templating, and a
variable targeting the **display name**. Both are legitimate uses that leave no
``${...}`` body reference, and a lint that demanded one rejected 20 of the 21
declarations in `extensions/templates/`.
"""

from __future__ import annotations

import pytest

from templates.domain.errors import InvalidManifestError
from templates.domain.manifests import VariableDecl, parse_source_manifest
from templates.domain.validation import (
    VARIABLE_NAME_PATTERN,
    body_variable_references,
    validate_body_variable_references,
    validate_display_name_variables_are_scoped,
    validate_variable_declarations,
)


def _decl(name, **kwargs):
    return VariableDecl(name=name, **kwargs)


class TestNameGrammar:
    def test_a_conforming_name_is_accepted(self):
        validate_variable_declarations([_decl("slack_channel_id_2", default="c")])

    @pytest.mark.parametrize(
        "name", ["Uppercase", "camelCase", "1leading", "has-dash", "has space", "", "_leading"]
    )
    def test_a_nonconforming_name_is_refused(self, name):
        # The grammar exists so the wire and storage forms are byte-identical: the
        # camelCase mapper is not injective over user-authored keys, so a name outside
        # it could reach a destination renamed.
        with pytest.raises(InvalidManifestError):
            validate_variable_declarations([_decl(name, default="x")])

    def test_the_pattern_is_the_one_ad_12_specifies(self):
        assert VARIABLE_NAME_PATTERN.pattern == r"^[a-z][a-z0-9_]*$"

    def test_a_duplicate_declaration_is_refused(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_variable_declarations([_decl("a", default=1), _decl("a", default=2)])
        assert "more than once" in str(exc.value)


class TestCredentialShapedNames:
    @pytest.mark.parametrize(
        "name",
        [
            "password",
            "api_key",
            "slack_token",
            "my_secret",
            "aws_access_key",
            "private_key_pem",
            "db_credential",
        ],
    )
    def test_a_credential_shaped_variable_is_refused(self, name):
        # Variables are persisted verbatim in run_parameters and shown on the job for
        # audit, so a variable DESIGNED to hold a secret makes the audit trail a
        # secret store. The bindings path is the only credential path.
        with pytest.raises(InvalidManifestError) as exc:
            validate_variable_declarations([_decl(name, default="x")])
        assert "credential-shaped" in str(exc.value)

    def test_the_refusal_names_the_alternative(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_variable_declarations([_decl("api_key", default="x")])
        assert "integration binding" in str(exc.value)

    @pytest.mark.parametrize(
        "name",
        [
            # A queue setting, not a credential. Substring matching rejected this, and
            # a lint that refuses correct manifests gets disabled rather than obeyed.
            "token_bucket_size",
            "max_words",
            "keyframe_interval",
            "secretariat",
        ],
    )
    def test_an_innocent_name_is_not_caught(self, name):
        validate_variable_declarations([_decl(name, default=1)])

    def test_the_heuristic_has_an_accepted_false_negative(self):
        # `secret_sauce` passes: the word is a prefix, not a suffix. A name-based rule
        # cannot avoid both error directions, and this direction is caught downstream
        # by the value-level secret scan at submission — the other direction is caught
        # by nothing.
        validate_variable_declarations([_decl("secret_sauce", default=1)])


class TestReferenceSurface:
    def test_it_counts_the_templates_syntax(self):
        assert body_variable_references({"a": "${one}"}) == {"one"}

    def test_it_counts_the_destinations_own_syntax(self):
        # `{{...}}` is the Prompts/Agents/node-config syntax. Templates must NOT
        # substitute it — that would bake in a value the prompt takes per execution —
        # but it IS a reference, and counting only `${...}` would report a working
        # variable as dead.
        assert body_variable_references("at most {{max_words}} words") == {"max_words"}

    def test_it_counts_both_in_one_body(self):
        assert body_variable_references({"a": "${one}", "b": "{{two}}"}) == {"one", "two"}

    def test_it_tolerates_whitespace_in_the_destination_syntax(self):
        assert body_variable_references("{{ max_words }}") == {"max_words"}

    def test_it_walks_a_structure_for_the_destination_syntax_too(self):
        assert body_variable_references({"nodes": [{"p": "{{model_id}}"}]}) == {"model_id"}


class TestUndeclaredReferences:
    def test_a_body_referencing_an_undeclared_variable_is_refused(self):
        # Unambiguously broken: the import can never substitute it, and without this
        # the only discovery is a user watching an import fail.
        with pytest.raises(InvalidManifestError) as exc:
            validate_body_variable_references({"a": "${ghost}"}, [])
        assert "undeclared" in str(exc.value)
        assert exc.value.error_code == "TEMPLATE-004"

    def test_every_undeclared_name_is_reported_at_once(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_body_variable_references({"a": "${one}", "b": "${two}"}, [])
        assert "one" in str(exc.value) and "two" in str(exc.value)

    def test_a_declared_reference_passes(self):
        validate_body_variable_references({"a": "${one}"}, [_decl("one", default=1)])


class TestUnusedDeclarations:
    def test_a_body_variable_nothing_references_is_refused(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_body_variable_references({"a": "static"}, [_decl("dead", default=1)])
        assert "nothing references" in str(exc.value)

    def test_the_refusal_names_all_three_remedies(self):
        # A refusal that does not say what to do gets worked around, not fixed.
        with pytest.raises(InvalidManifestError) as exc:
            validate_body_variable_references({"a": "static"}, [_decl("dead", default=1)])
        message = str(exc.value)
        assert "Reference them" in message
        assert "remove them" in message
        assert "display_name" in message

    def test_a_variable_only_the_destination_can_fill_is_refused(self):
        """The reversal. This case used to PASS, and that is how two defects shipped.

        Templates substitutes ``${...}`` and nothing else, so a body-targeted variable
        that appears only as ``{{name}}`` is collected on the import form, recorded on
        the job, and then dropped — the destination fills the token from its own runtime
        and never sees the supplied value. The lint counted ``{{...}}`` as a "use" to
        avoid reporting a Prompts slot as dead, which meant nothing checked the shape at
        all.

        Both shipped shapes are now refused here: ``sports-review-agent`` 1.0.0's
        ``{{model_id}}`` typo (every later version writes ``${model_id}``), and
        ``review-system-prompt``'s ``max_words``, which is a Prompts *slot* and should
        never have been declared as a template variable.
        """
        with pytest.raises(InvalidManifestError) as exc:
            validate_body_variable_references(
                "at most {{max_words}} words", [_decl("max_words", default=200)]
            )
        assert "only the destination can fill" in str(exc.value)
        assert exc.value.error_code == "TEMPLATE-004"

    def test_that_refusal_names_both_remedies(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_body_variable_references(
                {"model_id": "{{model_id}}"}, [_decl("model_id", default="m")]
            )
        message = str(exc.value)
        # Which remedy applies depends on what the value IS, and the author is the only
        # one who knows, so the refusal has to offer both rather than guess.
        assert "${name}" in message
        assert "remove the declaration" in message
        assert "{{model_id}}" in message

    def test_the_two_unused_shapes_are_reported_differently(self):
        """ "You referenced nothing" and "you referenced the wrong syntax" are different
        faults with different fixes, and one message for both sends half the authors to
        the wrong place."""
        with pytest.raises(InvalidManifestError) as never:
            validate_body_variable_references({"a": "static"}, [_decl("dead", default=1)])
        with pytest.raises(InvalidManifestError) as wrong_syntax:
            validate_body_variable_references({"a": "{{dead}}"}, [_decl("dead", default=1)])
        assert "nothing references" in str(never.value)
        assert "nothing references" not in str(wrong_syntax.value)

    def test_a_destination_token_that_is_not_declared_is_still_fine(self):
        """``{{image_url}}`` is written by the analyze-image node's ``imageSlot``. Nobody
        supplies it, so it must NOT be declared — and an undeclared one is not the
        lint's business, because ``${...}`` is the only syntax Templates owns."""
        validate_body_variable_references({"mediaUrl": "{{image_url}}"}, [])

    def test_a_variable_in_both_syntaxes_passes(self):
        """One ``${...}`` reference is enough: the declaration does something."""
        validate_body_variable_references({"a": "${n}", "b": "{{n}}"}, [_decl("n", default=1)])

    def test_a_display_name_variable_needs_no_body_reference(self):
        # The other real case: every shipped pipeline declares `pipeline_name`, which
        # targets the display-name surface and leaves no body reference at all.
        validate_body_variable_references(
            {"nodes": []}, [_decl("pipeline_name", substitute_into="display_name", default="P")]
        )

    def test_a_display_name_variable_may_still_be_referenced_in_the_body(self):
        validate_body_variable_references(
            {"n": "${pipeline_name}"},
            [_decl("pipeline_name", substitute_into="display_name", default="P")],
        )

    def test_a_body_targeted_variable_is_still_checked_beside_a_display_one(self):
        with pytest.raises(InvalidManifestError):
            validate_body_variable_references(
                {"nodes": []},
                [
                    _decl("pipeline_name", substitute_into="display_name", default="P"),
                    _decl("dead", default=1),
                ],
            )


class TestShippedContentConforms:
    """The lint has to accept the library it ships with, or it is not the right lint."""

    def _manifests(self):
        from pathlib import Path

        import yaml

        root = Path(__file__).resolve().parents[3].parent / "extensions/templates/resources"
        for path in sorted(root.glob("*/*/*/manifest.yaml")):
            yield path, parse_source_manifest(yaml.safe_load(path.read_text()))

    def test_every_shipped_resource_passes_the_declaration_lint(self):
        for path, manifest in self._manifests():
            try:
                validate_variable_declarations(manifest.spec.variables)
            except InvalidManifestError as exc:  # pragma: no cover
                pytest.fail(f"{path}: {exc}")

    def test_every_shipped_resource_passes_the_reference_lint(self):
        for path, manifest in self._manifests():
            body_path = path.parent / manifest.spec.body.path
            if not body_path.exists():  # pragma: no cover
                continue
            raw = body_path.read_text(errors="replace")
            try:
                import json

                body = json.loads(raw)
            except ValueError:
                body = raw
            try:
                validate_body_variable_references(body, manifest.spec.variables, ref=str(path))
            except InvalidManifestError as exc:  # pragma: no cover
                pytest.fail(f"{path}: {exc}")

    def test_every_shipped_pipeline_variable_declares_the_display_name_channel(self):
        # The count tracks the shipped library, so change it when a pipeline manifest
        # lands or leaves: it counts DECLARATIONS across every shipped version, and each
        # shipped pipeline ships one version declaring one display channel.
        # Before this check the channel was inferred, and the substituter applied every
        # variable to the display name — correct only by accident.
        #
        # The name check is a *suffix* match: the three Marengo pipelines name their
        # display variable `{modality}_pipeline_name`, not the bare `pipeline_name`.
        # That is deliberate: variables are
        # PACKAGE-scoped at import time, so three pipelines sharing the name
        # `pipeline_name` received ONE value — the first created a pipeline named by
        # another's default and the rest failed PIPE_003 duplicate-name.
        declared = 0
        for _path, manifest in self._manifests():
            for decl in manifest.spec.variables:
                if decl.name == "pipeline_name" or decl.name.endswith("_pipeline_name"):
                    assert decl.substitute_into == "display_name"
                    declared += 1
        # 65 plus the streaming clip-embeddings, transcript and video pipelines, plus the
        # nine live-source pipelines, plus the four OMC narrative package pipelines, plus
        # Default Video Pipeline 1.1.0 (its 1.0.0 still ships beside it), plus 1.0.1 of the
        # twelve pipelines that call a self-hosted model (each 1.0.0 still ships beside it),
        # plus the six news interview pipelines' 1.1.0 (which write the participant's role)
        # and the scene extraction router 1.0.2 (its dependency on Participants 2.0.0).
        assert declared == 101


class TestDisplayNameVariablesAreScoped:
    """Two resources in one package may not share a display-name variable.

    Variables are package-scoped at import — the surface is the union over the resources,
    so one name takes one value. For a display-name variable that means two resources are
    named the same thing, and the second create fails on a duplicate after the first has
    already been made: a half-imported package.

    This broke ``marengo-embeddings-suite`` (three pipelines, all declaring
    ``pipeline_name``; one created under another's default, the rest ``PIPE_003``). The
    remedy applied then was a naming convention, held by nothing. This is the gate.
    """

    def test_two_resources_sharing_one_display_name_variable_are_refused(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_display_name_variables_are_scoped(
                {
                    "pipeline.video": [
                        {"name": "pipeline_name", "substitute_into": "display_name", "default": "V"}
                    ],
                    "pipeline.audio": [
                        {"name": "pipeline_name", "substitute_into": "display_name", "default": "A"}
                    ],
                },
                ref="package 'marengo-embeddings-suite'",
            )
        message = str(exc.value)
        assert "pipeline_name" in message
        # Both ends named: "which resources" is the only way to know what to rename.
        assert "pipeline.video" in message and "pipeline.audio" in message
        assert exc.value.error_code == "TEMPLATE-004"

    def test_per_resource_names_pass(self):
        """The shape the live fix adopted, now actually enforced."""
        validate_display_name_variables_are_scoped(
            {
                "pipeline.video": [
                    {
                        "name": "video_pipeline_name",
                        "substitute_into": "display_name",
                        "default": "V",
                    }
                ],
                "pipeline.audio": [
                    {
                        "name": "audio_pipeline_name",
                        "substitute_into": "display_name",
                        "default": "A",
                    }
                ],
            }
        )

    def test_a_shared_BODY_variable_is_still_allowed(self):
        """Deliberately not checked: asking once and substituting the answer into several
        resources is what a package-scoped body variable is FOR. Refusing it would break
        the feature rather than protect it."""
        validate_display_name_variables_are_scoped(
            {
                "pipeline.video": [{"name": "bucket", "default": "b"}],
                "pipeline.audio": [{"name": "bucket", "default": "b"}],
            }
        )

    def test_one_resource_declaring_it_once_is_fine(self):
        validate_display_name_variables_are_scoped(
            {
                "pipeline.video": [
                    {"name": "pipeline_name", "substitute_into": "display_name", "default": "V"}
                ],
                "prompt.x": [{"name": "bucket", "default": "b"}],
            }
        )

    def test_every_collision_is_reported_at_once(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_display_name_variables_are_scoped(
                {
                    "a": [
                        {"name": "one", "substitute_into": "display_name"},
                        {"name": "two", "substitute_into": "display_name"},
                    ],
                    "b": [
                        {"name": "one", "substitute_into": "display_name"},
                        {"name": "two", "substitute_into": "display_name"},
                    ],
                }
            )
        assert "'one'" in str(exc.value) and "'two'" in str(exc.value)

    def test_the_name_keyed_map_shape_is_accepted_too(self):
        """Releases store declarations in either shape; the gate must read both."""
        with pytest.raises(InvalidManifestError):
            validate_display_name_variables_are_scoped(
                {
                    "a": {"pipeline_name": {"substitute_into": "display_name", "default": "V"}},
                    "b": {"pipeline_name": {"substitute_into": "display_name", "default": "A"}},
                }
            )


class TestShippedPackagesAreScoped:
    def test_no_shipped_package_shares_a_display_name_variable(self):
        """The library the gate ships with has to pass it.

        Reads each package's NEWEST version and resolves each ref the way publish does
        (highest matching the caret floor), because that is the combination a publish of
        the current tree would actually gate.
        """
        from pathlib import Path

        import yaml

        root = Path(__file__).resolve().parents[3].parent / "extensions/templates"
        available: dict[str, set[str]] = {}
        declarations: dict[tuple[str, str], list] = {}
        for path in sorted((root / "resources").glob("*/*/*/manifest.yaml")):
            entry_id, version = path.parent.parent.name, path.parent.name
            available.setdefault(entry_id, set()).add(version)
            declarations[(entry_id, version)] = (
                yaml.safe_load(path.read_text())["spec"].get("variables") or []
            )

        def key(v: str) -> tuple[int, ...]:
            return tuple(int(part) for part in v.split("."))

        for package_dir in sorted({p.parent for p in (root / "packages").glob("*/*")}):
            newest = max(
                (d.name for d in package_dir.iterdir() if d.is_dir()),
                key=key,
            )
            manifest = yaml.safe_load((package_dir / newest / "manifest.yaml").read_text())
            by_logical_id = {}
            for resource in manifest["spec"]["resources"]:
                ref = resource["resource_ref"]
                floor = key(resource["version_range"].lstrip("^~"))
                candidates = [
                    v for v in available.get(ref, ()) if key(v) >= floor and key(v)[0] == floor[0]
                ]
                if not candidates:
                    continue
                resolved = max(candidates, key=key)
                by_logical_id[resource["logical_id"]] = declarations[(ref, resolved)]
            validate_display_name_variables_are_scoped(
                by_logical_id, ref=f"package {package_dir.name!r}@{newest}"
            )


class TestHydratedPipelinesPinOneVersionPerNodeType:
    def test_no_hydrated_body_mixes_node_versions(self):
        """The deploy worker refuses a pipeline that uses one node type at two versions
        (``PIPE_MIXED_NODE_VERSIONS``) — but only at deploy time, after hydration has
        already created the pipeline row ``failed``. default-subtitle-pipeline 1.0.0
        shipped exactly that (representation-register at 1.0.0 and 1.1.0) and was caught
        on a live deploy. Catch it here, for every version a deploy actually instantiates.

        Scoped to the hydration pins rather than every shipped version: superseded
        versions are immutable history (video 1.3.0 mixes s3-copy 1.1.0/1.2.0 and
        nobody instantiates it), and editing them is forbidden anyway.

        The pins used to be four ``HYDRATED_*`` tuple literals in
        ``infra/constants/_services/templates.py``, read from here with ``ast`` to avoid
        importing ``infra`` from a backend test. c381d6958 deleted them and derives the set
        instead: ``infra/hydration.py`` takes the highest ``spec.hydration.platform: true``
        version of each resource. This mirrors that derivation over the manifests rather
        than importing it, keeping the no-import property — and it fails loudly if the
        declaration disappears, rather than silently checking nothing.
        """
        import json
        from pathlib import Path

        import yaml

        repo = Path(__file__).resolve().parents[3].parent
        pipelines = repo / "extensions/templates/resources/pipelines"

        def _semver(version: str) -> tuple[int, ...]:
            return tuple(int(part) for part in version.split("."))

        platform: dict[str, list[str]] = {}
        for manifest_path in sorted(pipelines.glob("*/*/manifest.yaml")):
            manifest = yaml.safe_load(manifest_path.read_text()) or {}
            hydration = ((manifest.get("spec") or {}).get("hydration")) or {}
            if hydration.get("platform"):
                platform.setdefault(manifest_path.parent.parent.name, []).append(
                    manifest_path.parent.name
                )
        pins = {(entry, max(versions, key=_semver)) for entry, versions in platform.items()}
        assert pins, (
            "no hydration pins derived — has `spec.hydration.platform` been renamed? "
            "See infra/hydration.py."
        )

        mixed = {}
        for entry_id, version in sorted(pins):
            body_path = (
                repo / "extensions/templates/resources/pipelines" / entry_id / version / "body.json"
            )
            if not body_path.exists():
                continue
            versions: dict[str, set[str]] = {}
            for node in json.loads(body_path.read_text()).get("nodes", []):
                if node.get("version"):
                    versions.setdefault(node["nodeType"], set()).add(node["version"])
            conflicts = {t: sorted(v) for t, v in versions.items() if len(v) > 1}
            if conflicts:
                mixed[f"{entry_id}/{version}"] = conflicts
        assert mixed == {}, f"hydrated pipeline bodies pin a node type at several versions: {mixed}"

    def test_no_latest_importable_pipeline_mixes_node_versions(self):
        """The same refusal, for what an operator can IMPORT rather than what deploys hydrate.

        The hydration-pin guard above does not see standalone pipeline resources, so three
        news-persona native pipelines shipped with ``update-asset-metadata`` at 2.0.0 and
        1.1.0: they preview and import cleanly and are created ``failed`` by the deploy worker
        (``PIPE_MIXED_NODE_VERSIONS``) — caught on a test deployment, not here. Scoped to each resource's
        LATEST version, which is what the catalog offers.
        """
        mixed = {}
        for name, version, nodes in _latest_pipeline_bodies():
            seen: dict[str, set[str]] = {}
            for node in nodes:
                if node.get("version"):
                    seen.setdefault(node["nodeType"], set()).add(node["version"])
            conflicts = {t: sorted(v) for t, v in seen.items() if len(v) > 1}
            if conflicts:
                mixed[f"{name}/{version}"] = conflicts
        assert mixed == {}, (
            f"importable pipeline bodies pin a node type at several versions: {mixed}"
        )

    def test_every_latest_audio_normalize_is_given_its_source(self):
        """``audio-normalize`` with no ``source_uri`` falls back to a canonical content-bucket
        path that ingested media never occupies, finds nothing and reports ``no_audio_stream``
        — which the NEXT node then fails on, so the error names the wrong step.
        ``native-diarization-pipeline`` 1.2.0 fixed this with a ``presign-url`` resolver; the
        three news-persona native pipelines were forked from the pre-fix base, and on a test deployment
        every run failed (``no s3:// audio URI to segment``).
        """
        unsourced = [
            f"{name}/{version}:{node.get('instanceId')}"
            for name, version, nodes in _latest_pipeline_bodies()
            for node in nodes
            if node.get("nodeType") == "audio-normalize"
            # 1.1.0 resolves the asset's `source/original` representation itself when no
            # `source_uri` is given, so only 1.0.x needs one wired in.
            and str(node.get("version") or "").startswith("1.0.")
            and not (node.get("configuration") or {}).get("source_uri")
        ]
        assert unsourced == [], (
            f"audio-normalize with no source_uri (resolves to nothing): {unsourced}"
        )


def _latest_pipeline_bodies():
    """``(name, version, nodes)`` for the LATEST shipped version of every pipeline resource."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[3].parent / "extensions/templates/resources/pipelines"

    def _ver(v: str) -> tuple:
        return tuple(int(x) if x.isdigit() else x for x in v.split("."))

    for entry in sorted(p for p in root.iterdir() if p.is_dir()):
        versions = [v for v in entry.iterdir() if (v / "body.json").exists()]
        if versions:
            latest = max(versions, key=lambda v: _ver(v.name))
            yield (
                entry.name,
                latest.name,
                json.loads((latest / "body.json").read_text()).get("nodes", []),
            )
