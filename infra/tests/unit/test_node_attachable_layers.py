"""The node-attachable layer allowlist and its four mirrors.

``NODE_ATTACHABLE_LAYERS`` is the source of truth, and four other places have to
agree with it. They exist as separate copies for a reason that is not stylistic:

- ``LAYER_NAMES`` decides what is BUILT. An allowlisted name with no build resolves
  to no ARN, attaches nothing, and the node fails at first invocation with an
  ``ImportError``.
- ``layers/<name>/pyproject.toml`` + the workspace ``members`` list decide what
  CodeBuild can ``uv export --package <name>``. A missing member fails the build
  with "package not found in workspace", which is at least loud — but a missing
  pyproject with a present member fails at lock time for everyone.
- ``backend/src/nodes/domain/models.py`` mirrors the layer-count limits, because it
  is Lambda code and ``infra/constants/`` is not deployed with it.
- ``scripts/lint-lambda-packaging.py`` mirrors the PROVIDES map, because it runs
  standalone in pre-commit with no CDK import path.

Every one of those is a drift the tests below catch, because none of them fails
loudly on its own.

"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from constants import LambdaLayers

REPO_ROOT = Path(__file__).resolve().parents[3]
LAYERS_ROOT = REPO_ROOT / "layers"
WORKSPACE_PYPROJECT = LAYERS_ROOT / "pyproject.toml"
PACKAGING_LINT = REPO_ROOT / "scripts" / "lint-lambda-packaging.py"
NODES_MODELS = REPO_ROOT / "backend" / "src" / "nodes" / "domain" / "models.py"
NODE_RUNTIME = REPO_ROOT / "backend" / "src" / "pipelines" / "infra" / "node_runtime.py"


class TestAllowlistShape:
    def test_the_two_shipped_layers_are_allowlisted(self):
        assert set(LambdaLayers.NODE_ATTACHABLE_LAYERS) == {"imaging-python", "ffmpeg-python"}

    def test_every_entry_has_a_description(self):
        """The description is what a node author reads to decide whether a layer
        already provides a dependency instead of bundling it, so an empty one makes
        the allowlist unusable as documentation."""
        for name, description in LambdaLayers.NODE_ATTACHABLE_LAYERS.items():
            assert description.strip(), name

    def test_every_allowlisted_layer_is_also_built(self):
        """The headline invariant. A name here with no entry in ``LAYER_NAMES``
        resolves to no SSM ARN parameter — the node deploys and fails on import."""
        missing = set(LambdaLayers.NODE_ATTACHABLE_LAYERS) - set(LambdaLayers.LAYER_NAMES)
        assert not missing, (
            f"allowlisted layer(s) {sorted(missing)} are not in LAYER_NAMES, so nothing "
            "builds them and no ARN parameter is ever published"
        )

    def test_allowlisted_names_do_not_collide_with_domain_layers(self):
        """``domain-*`` layers are projected per backend domain and are not
        node-attachable; a name in both sets would make the same SSM path mean two
        different things."""
        assert not set(LambdaLayers.NODE_ATTACHABLE_LAYERS) & set(LambdaLayers.DOMAIN_LAYER_NAMES)

    def test_every_allowlisted_layer_declares_what_it_provides(self):
        assert set(LambdaLayers.NODE_ATTACHABLE_LAYER_PROVIDES) == set(
            LambdaLayers.NODE_ATTACHABLE_LAYERS
        )
        for name, provides in LambdaLayers.NODE_ATTACHABLE_LAYER_PROVIDES.items():
            assert provides, name


class TestLayerSourcesExist:
    @pytest.mark.parametrize("layer_name", sorted(LambdaLayers.NODE_ATTACHABLE_LAYERS))
    def test_the_layer_has_a_pyproject(self, layer_name):
        assert (LAYERS_ROOT / layer_name / "pyproject.toml").is_file()

    @pytest.mark.parametrize("layer_name", sorted(LambdaLayers.NODE_ATTACHABLE_LAYERS))
    def test_the_layer_is_a_workspace_member(self, layer_name):
        """CodeBuild builds each layer with
        ``uv export --frozen --no-editable --no-dev --package <name>``, which only
        resolves for a workspace member."""
        members = WORKSPACE_PYPROJECT.read_text(encoding="utf-8")
        assert f'"{layer_name}"' in members

    @pytest.mark.parametrize("layer_name", sorted(LambdaLayers.NODE_ATTACHABLE_LAYERS))
    def test_the_layer_is_deps_only(self, layer_name):
        """No ``[build-system]``, so uv treats it as an UNPACKAGED member.

        A packaged member makes ``uv export`` emit a ``./<name>`` self-reference
        that pip in CodeBuild cannot build — the failure the domain-* and
        authorizer-deps layers are already shaped to avoid.
        """
        content = (LAYERS_ROOT / layer_name / "pyproject.toml").read_text(encoding="utf-8")
        # Anchored to a real TOML table header — the file's own comments explain why
        # there is no build-system, and a substring match would flag that prose.
        assert not re.search(r"^\[build-system\]", content, re.MULTILINE), (
            f"{layer_name} declares a build-system, so uv will treat it as packaged and "
            "`uv export --package` will emit an unbuildable self-reference"
        )

    @pytest.mark.parametrize("layer_name", sorted(LambdaLayers.NODE_ATTACHABLE_LAYERS))
    def test_the_layer_declares_dependencies(self, layer_name):
        """A deps-only layer with no dependencies would build an empty ZIP and
        publish an ARN that provides nothing."""
        content = (LAYERS_ROOT / layer_name / "pyproject.toml").read_text(encoding="utf-8")
        assert re.search(r"^dependencies\s*=\s*\[", content, re.MULTILINE)

    def test_the_declared_dependencies_cover_what_the_layer_advertises(self):
        """A layer promising ``pyvips`` must actually pin something that installs it.

        The PROVIDES map is what the packaging lint tells node authors to trust, so
        a layer advertising an import it does not install would send an author to a
        layer that cannot help them.
        """
        distribution_for_import = {
            "pyvips": ("pyvips",),
            "numpy": ("numpy",),
            "imageio_ffmpeg": ("imageio-ffmpeg", "imageio_ffmpeg"),
        }
        for layer_name, provides in LambdaLayers.NODE_ATTACHABLE_LAYER_PROVIDES.items():
            content = (LAYERS_ROOT / layer_name / "pyproject.toml").read_text(encoding="utf-8")
            for import_name in provides:
                candidates = distribution_for_import[import_name]
                assert any(f'"{dist}' in content for dist in candidates), (
                    f"{layer_name} advertises '{import_name}' but pins none of {candidates}"
                )

    def test_ffmpeg_layer_does_not_pin_the_confusable_wrapper_package(self):
        """The PyPI package ``ffmpeg-python`` is a wrapper around a SYSTEM ffmpeg and
        bundles no binary. The layer shares its name because that is the capability
        a node asks for; pinning the wrapper would produce a layer with a wrapper
        and nothing to wrap."""
        content = (LAYERS_ROOT / "ffmpeg-python" / "pyproject.toml").read_text(encoding="utf-8")
        dependencies = content.split("dependencies", 1)[1]
        assert '"ffmpeg-python' not in dependencies


class TestLayerCountLimits:
    def test_a_node_may_declare_exactly_two(self):
        """Lambda allows five layers and three are reserved
        (node-middleware-python, shared-utilities, Powertools). Two is the whole
        design pressure behind bundling pyvips and numpy in ONE layer."""
        assert LambdaLayers.MAX_LAYERS_PER_FUNCTION == 5
        assert LambdaLayers.RESERVED_MIDDLEWARE_LAYERS == 3
        assert LambdaLayers.MAX_NODE_DECLARED_LAYERS == 2

    def test_the_limit_is_derived_not_hardcoded(self):
        assert (
            LambdaLayers.MAX_NODE_DECLARED_LAYERS
            == LambdaLayers.MAX_LAYERS_PER_FUNCTION - LambdaLayers.RESERVED_MIDDLEWARE_LAYERS
        )

    def test_the_domain_model_mirrors_the_limits(self):
        """``backend/src/nodes/domain/models.py`` cannot import ``infra/constants``
        (a CDK package, not deployed with the Lambda), so it restates these. A
        drift would let a manifest declare more layers than can be attached."""
        content = NODES_MODELS.read_text(encoding="utf-8")
        for name, value in (
            ("MAX_LAYERS_PER_FUNCTION", LambdaLayers.MAX_LAYERS_PER_FUNCTION),
            ("RESERVED_MIDDLEWARE_LAYERS", LambdaLayers.RESERVED_MIDDLEWARE_LAYERS),
        ):
            assert re.search(rf"^{name}\s*=\s*{value}\b", content, re.MULTILINE), name

    def test_the_provisioning_guard_mirrors_the_ceiling(self):
        """``node_runtime`` is where overflow RAISES, so its ceiling has to be
        Lambda's real one — a lower value would reject deployable nodes and a
        higher one would let CreateFunction do the rejecting."""
        content = NODE_RUNTIME.read_text(encoding="utf-8")
        assert re.search(
            rf"^MAX_LAYERS_PER_FUNCTION\s*=\s*{LambdaLayers.MAX_LAYERS_PER_FUNCTION}\b",
            content,
            re.MULTILINE,
        )


class TestPackagingLintMirror:
    def test_the_lint_mirrors_the_provides_map(self):
        """``scripts/lint-lambda-packaging.py`` runs standalone in pre-commit with
        no CDK import path, so it restates the map. A drift makes the lint advise a
        node author to declare a layer that does not provide what they need."""
        namespace: dict[str, object] = {}
        source = PACKAGING_LINT.read_text(encoding="utf-8")
        # Execute only the constant assignment rather than importing the script,
        # which would run its argument-free main() on import in some layouts.
        block = re.search(
            r"NODE_ATTACHABLE_LAYER_PROVIDES: dict\[str, tuple\[str, \.\.\.\]\] = \{.*?\n\}",
            source,
            re.DOTALL,
        )
        assert block, "could not find the mirrored PROVIDES map in the lint script"
        exec(
            block.group(0).replace(
                "NODE_ATTACHABLE_LAYER_PROVIDES: dict[str, tuple[str, ...]]", "PROVIDES"
            ),
            namespace,
        )  # noqa: S102

        assert namespace["PROVIDES"] == dict(LambdaLayers.NODE_ATTACHABLE_LAYER_PROVIDES)


class TestSSMAllowlistPath:
    def test_the_path_sits_under_the_layers_namespace(self):
        path = LambdaLayers.SSMPaths.node_attachable_layers("ml2", "dev")
        assert path == "/ml2/dev/layers/node-attachable"

    def test_the_path_cannot_collide_with_a_layer_arn_path(self):
        """A layer ARN path is ``…/layers/{name}/python{ver}/{arch}/arn``. If a
        layer were ever named ``node-attachable`` the allowlist parameter and that
        layer's subtree would share a prefix — harmless for a get_parameter, but it
        would break any recursive read of the layers namespace."""
        assert "node-attachable" not in LambdaLayers.ALL_LAYER_NAMES


class TestShippedManifestsRespectTheContract:
    """Every node manifest in the tree, checked against the allowlist and limits.

    The seeder enforces this at deploy; asserting it here means a bad manifest
    fails the test suite instead of a CloudFormation custom resource.
    """

    @staticmethod
    def _manifests() -> list[Path]:
        return sorted((REPO_ROOT / "extensions" / "nodes").rglob("node-manifest.json"))

    def test_there_are_manifests_to_check(self):
        assert self._manifests()

    def test_every_declared_layer_is_allowlisted(self):
        for manifest_path in self._manifests():
            declared = json.loads(manifest_path.read_text(encoding="utf-8")).get("layers") or []
            unknown = set(declared) - set(LambdaLayers.NODE_ATTACHABLE_LAYERS)
            assert not unknown, f"{manifest_path}: unknown layer(s) {sorted(unknown)}"

    def test_no_manifest_exceeds_the_declaration_limit(self):
        for manifest_path in self._manifests():
            declared = json.loads(manifest_path.read_text(encoding="utf-8")).get("layers") or []
            assert len(declared) <= LambdaLayers.MAX_NODE_DECLARED_LAYERS, manifest_path

    def test_no_manifest_declares_an_arn(self):
        for manifest_path in self._manifests():
            declared = json.loads(manifest_path.read_text(encoding="utf-8")).get("layers") or []
            for name in declared:
                assert not str(name).startswith("arn:"), f"{manifest_path}: {name}"

    def test_no_container_node_declares_layers(self):
        """Container Lambdas cannot attach layers at all."""
        node_root = REPO_ROOT / "extensions" / "nodes"
        container_dirs = {d.parent for d in node_root.rglob("Dockerfile*")}
        for manifest_path in self._manifests():
            if manifest_path.parent not in container_dirs:
                continue
            declared = json.loads(manifest_path.read_text(encoding="utf-8")).get("layers") or []
            assert not declared, (
                f"{manifest_path} is container-packaged and declares {declared}; container "
                "Lambdas cannot attach layers — bake the dependency into the image"
            )
