"""Node manifest ``layers`` declarations.

The mechanism exists because of one failure mode: **a layer name that resolves to
nothing produces a node that deploys cleanly and fails at first invocation with an
ImportError.** Validation is therefore split across two places for reasons that are
not stylistic, and the split is what these tests pin:

- The **domain model** checks SHAPE only — strings, no ARNs, no duplicates, at most
  two — because it is Lambda code and ``infra/constants/`` (where the allowlist
  lives) is not deployed with the function.
- The **seeder** checks MEMBERSHIP and container compatibility, because both need
  something the manifest alone does not carry: the allowlist (via SSM) and whether
  the build produced a container image.

"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from domain.models import MAX_NODE_DECLARED_LAYERS, NodeVersionDefinition


def _manifest(**overrides) -> dict:
    base = {
        "node_id": "shot-embed",
        "version": "1.0.0",
        "runtime": "python3.13",
        "category": "media_processing",
        "title": "Shot Embed",
        "execution_pattern": "lambda",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Domain model — SHAPE only
# ---------------------------------------------------------------------------


class TestLayersShapeValidation:
    def test_layers_defaults_to_empty(self):
        assert NodeVersionDefinition.model_validate(_manifest()).layers == []

    def test_a_valid_declaration_is_accepted(self):
        definition = NodeVersionDefinition.model_validate(
            _manifest(layers=["ffmpeg-python", "imaging-python"])
        )
        assert definition.layers == ["ffmpeg-python", "imaging-python"]

    def test_the_model_does_NOT_check_membership(self):
        """Membership is the seeder's job — the allowlist lives in a CDK package
        that is not deployed with this Lambda. A model that guessed at membership
        would either reject valid layers or need its own copy of the list."""
        definition = NodeVersionDefinition.model_validate(_manifest(layers=["not-a-real-layer"]))
        assert definition.layers == ["not-a-real-layer"]

    def test_an_arn_is_rejected(self):
        """An ARN in a manifest is unportable — it names an account, a region and a
        version — and would resolve to nothing at provision time."""
        with pytest.raises(ValueError, match="NAMES, not ARNs"):
            NodeVersionDefinition.model_validate(
                _manifest(layers=["arn:aws:lambda:us-east-1:1:layer:imaging-python:3"])
            )

    def test_duplicates_are_rejected(self):
        # Lambda counts a repeated layer twice against the five-layer ceiling, so a
        # duplicate would burn the node's whole budget for one layer.
        with pytest.raises(ValueError, match="duplicate"):
            NodeVersionDefinition.model_validate(
                _manifest(layers=["imaging-python", "imaging-python"])
            )

    def test_more_than_two_is_rejected(self):
        with pytest.raises(ValueError) as exc:
            NodeVersionDefinition.model_validate(_manifest(layers=["a", "b", "c"]))
        message = str(exc.value)
        assert "at most 2" in message
        # The reason is stated, not just the number — three layers are already spoken
        # for by platform middleware.
        assert "reserved" in message

    def test_the_limit_matches_the_derived_constant(self):
        assert MAX_NODE_DECLARED_LAYERS == 2
        NodeVersionDefinition.model_validate(
            _manifest(layers=[f"layer-{i}" for i in range(MAX_NODE_DECLARED_LAYERS)])
        )

    @pytest.mark.parametrize("bad", ["", "   "])
    def test_blank_names_are_rejected(self, bad):
        with pytest.raises(ValueError, match="non-empty layer names"):
            NodeVersionDefinition.model_validate(_manifest(layers=[bad]))

    @pytest.mark.parametrize("bad", [" imaging-python", "imaging-python "])
    def test_surrounding_whitespace_is_rejected_rather_than_stripped(self, bad):
        """Stripping would make the manifest and the SSM path silently disagree with
        what the author wrote, and a manifest is a reviewed artefact — a stray space
        is worth surfacing."""
        with pytest.raises(ValueError, match="whitespace"):
            NodeVersionDefinition.model_validate(_manifest(layers=[bad]))


# ---------------------------------------------------------------------------
# Seeder — MEMBERSHIP + container compatibility
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _seeder_env(monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
    monkeypatch.setenv("ENVIRONMENT", "dev")


def _ssm(*, allowlist: str | None = "imaging-python,ffmpeg-python", image_uri: str | None = None):
    """An SSM stub answering the two parameters the check reads."""
    client = MagicMock()

    def _get_parameter(Name: str):  # noqa: N803 — boto3 kwarg casing
        if Name.endswith("/layers/node-attachable"):
            value = allowlist
        elif Name.endswith("/image-uri"):
            value = image_uri
        else:
            value = None
        if value is None:
            raise ClientError(
                {"Error": {"Code": "ParameterNotFound", "Message": "not found"}}, "GetParameter"
            )
        return {"Parameter": {"Value": value}}

    client.get_parameter.side_effect = _get_parameter
    return client


def _validate(definition, **ssm_kwargs) -> None:
    from workers.seed_catalog.logic import _validate_layer_declarations

    _validate_layer_declarations(_ssm(**ssm_kwargs), definition)


class TestSeederMembershipCheck:
    def test_an_allowlisted_layer_passes(self):
        _validate(NodeVersionDefinition.model_validate(_manifest(layers=["imaging-python"])))

    def test_no_declared_layers_makes_no_ssm_calls(self):
        """A node that declares nothing must not pay for the check — which is the
        overwhelming majority of nodes."""
        from workers.seed_catalog.logic import _validate_layer_declarations

        client = MagicMock()
        _validate_layer_declarations(client, NodeVersionDefinition.model_validate(_manifest()))
        client.get_parameter.assert_not_called()

    def test_an_unknown_layer_fails_the_manifest(self):
        from workers.seed_catalog.logic import LayerDeclarationError

        with pytest.raises(LayerDeclarationError) as exc:
            _validate(NodeVersionDefinition.model_validate(_manifest(layers=["imaging-pyton"])))
        message = str(exc.value)
        assert "imaging-pyton" in message
        # The allowed set is listed, so a typo is self-diagnosing.
        assert "imaging-python" in message

    def test_the_error_names_the_node_and_version(self):
        from workers.seed_catalog.logic import LayerDeclarationError

        with pytest.raises(LayerDeclarationError) as exc:
            _validate(NodeVersionDefinition.model_validate(_manifest(layers=["ghost"])))
        assert "shot-embed" in str(exc.value)
        assert "1.0.0" in str(exc.value)

    def test_a_missing_allowlist_parameter_is_fatal(self):
        """Neither fallback is acceptable. "Allow everything" lets a typo through on
        precisely the deployment where nothing has verified the layers exist;
        "allow nothing" fails every manifest that legitimately declares one."""
        from workers.seed_catalog.logic import LayerDeclarationError

        with pytest.raises(LayerDeclarationError, match="allowlist parameter"):
            _validate(
                NodeVersionDefinition.model_validate(_manifest(layers=["imaging-python"])),
                allowlist=None,
            )

    def test_an_empty_allowlist_value_reads_as_missing(self):
        """An empty value and an absent parameter collapse into one case, and that is
        correct rather than sloppy: SSM refuses to write an empty StringList, so a
        blank value means the parameter carries nothing usable — indistinguishable,
        for the purpose of validating a name against it, from not being there.
        Either way the answer is "the allowlist could not be read", not "nothing is
        allowed"."""
        from workers.seed_catalog.logic import LayerDeclarationError

        with pytest.raises(LayerDeclarationError, match="allowlist parameter"):
            _validate(
                NodeVersionDefinition.model_validate(_manifest(layers=["imaging-python"])),
                allowlist="",
            )

    def test_allowlist_entries_are_whitespace_tolerant(self):
        # A StringList round-tripped through CloudFormation can pick up spaces.
        _validate(
            NodeVersionDefinition.model_validate(_manifest(layers=["ffmpeg-python"])),
            allowlist="imaging-python, ffmpeg-python",
        )


class TestSeederContainerCheck:
    def test_a_container_node_declaring_layers_is_rejected(self):
        """Container Lambdas cannot attach layers at all — the provisioner omits
        Runtime, Handler and Layers when creating from an image. A manifest carrying
        both would document a dependency the function does not have."""
        from workers.seed_catalog.logic import LayerDeclarationError

        with pytest.raises(LayerDeclarationError) as exc:
            _validate(
                NodeVersionDefinition.model_validate(_manifest(layers=["imaging-python"])),
                image_uri="123.dkr.ecr.us-east-1.amazonaws.com/nodes@sha256:abc",
            )
        message = str(exc.value)
        assert "container-packaged" in message
        # The remedy is named.
        assert "bake the dependency into the image" in message

    def test_a_container_node_declaring_nothing_is_fine(self):
        _validate(
            NodeVersionDefinition.model_validate(_manifest()),
            image_uri="123.dkr.ecr.us-east-1.amazonaws.com/nodes@sha256:abc",
        )

    def test_the_container_check_precedes_the_membership_check(self):
        """Both are wrong here. Reporting "unknown layer" would send the author to
        fix a name on a node that cannot have layers at all."""
        from workers.seed_catalog.logic import LayerDeclarationError

        with pytest.raises(LayerDeclarationError, match="container-packaged"):
            _validate(
                NodeVersionDefinition.model_validate(_manifest(layers=["ghost"])),
                image_uri="123.dkr.ecr.us-east-1.amazonaws.com/nodes@sha256:abc",
                allowlist="imaging-python",
            )
