"""Tests for the multi-platform pipeline-node image build (audio-intelligence OI-6).

The property that matters is that **each project builds only what it can build
natively**. Emulation is not an option here: a PyTorch serving image takes tens of
minutes to build natively and QEMU multiplies that by roughly an order of
magnitude, so an emulated build hits the timeout instead of producing an image.

So the CodeBuild image and the `TARGET_PLATFORM` handed to the buildspec must agree,
always — a project wired to the wrong build image would otherwise either emulate
silently or produce an image that fails at every cold start with an exec-format
error, long after the deploy went green.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_s3_assets as s3_assets

from constructs.content.pipeline_node_image_build import (
    PipelineNodeImageBuild,
    PipelineNodeImageBuildProps,
    load_image_registry,
)
from stacks.pipeline_node_build_stack import PipelineNodeBuildStack

REPO_ROOT = Path(__file__).resolve().parents[3].parent
BUILDSPEC = REPO_ROOT / "layers" / "build_config" / "buildspec-pipeline-node-images.yml"


def _build(platform: str | None = None):
    app = App()
    stack = Stack(app, "TestStack", env={"account": "123456789012", "region": "us-east-1"})
    repo = ecr.Repository(stack, "Images", repository_name="ml-dev-pipeline-nodes")
    asset = s3_assets.Asset(stack, "Source", path=str(Path(__file__).parent))
    kwargs = {
        "resource_prefix": "ml",
        "environment": "dev",
        "repository": repo,
        "source_asset": asset,
    }
    if platform is not None:
        kwargs["target_platform"] = platform
    PipelineNodeImageBuild(stack, "Build", props=PipelineNodeImageBuildProps(**kwargs))
    return assertions.Template.from_stack(stack)


def _write_node(root, node_id: str, version: str, build: dict) -> None:
    """Lay down the one file the build-set derivation reads: a node-manifest.json
    with a ``build`` block (the registry file it replaced is gone; see
    layers/build_config/node_registry.py)."""
    version_dir = root / "extensions" / "nodes" / node_id / version
    (version_dir / "src").mkdir(parents=True, exist_ok=True)
    (version_dir / "node-manifest.json").write_text(
        json.dumps(
            {"node_id": node_id, "version": version, "runtime": "python3.13", "build": build}
        ),
        encoding="utf-8",
    )


def _project(template: assertions.Template) -> dict:
    return list(template.find_resources("AWS::CodeBuild::Project").values())[0]["Properties"]


def _env_var(project: dict, name: str) -> str | None:
    for var in project["Environment"]["EnvironmentVariables"]:
        if var["Name"] == name:
            return var["Value"]
    return None


class TestPlatformSelection:
    def test_arm64_is_the_default(self) -> None:
        """Every pre-OI-6 caller passes no platform and was building arm64."""
        project = _project(_build())
        assert _env_var(project, "TARGET_PLATFORM") == "linux/arm64"
        assert "ARM" in project["Environment"]["Type"]

    def test_amd64_selects_an_x86_build_image(self) -> None:
        project = _project(_build("linux/amd64"))
        assert _env_var(project, "TARGET_PLATFORM") == "linux/amd64"
        # LINUX_CONTAINER, not ARM_CONTAINER — this is the whole point.
        assert project["Environment"]["Type"] == "LINUX_CONTAINER"

    def test_the_build_image_and_target_always_agree(self) -> None:
        for platform, expect_arm in (("linux/arm64", True), ("linux/amd64", False)):
            project = _project(_build(platform))
            is_arm = "ARM" in project["Environment"]["Type"]
            assert is_arm is expect_arm, f"{platform} got {project['Environment']['Type']}"

    def test_docker_needs_privileged_mode_either_way(self) -> None:
        for platform in ("linux/arm64", "linux/amd64"):
            assert _project(_build(platform))["Environment"]["PrivilegedMode"] is True

    def test_an_unsupported_platform_fails_at_synth(self) -> None:
        with pytest.raises(ValueError, match="target_platform"):
            _build("linux/riscv64")


class TestBuildspecContract:
    """The buildspec is the other half of the contract; assert the parts the
    construct depends on rather than trusting the two to stay in step."""

    def test_it_refuses_a_host_that_cannot_build_the_target(self) -> None:
        text = BUILDSPEC.read_text(encoding="utf-8")
        assert "cannot natively build" in text
        assert "uname -m" in text

    def test_it_skips_entries_of_the_other_platform(self) -> None:
        text = BUILDSPEC.read_text(encoding="utf-8")
        assert 'if [ "$IMAGE_PLATFORM" != "$TARGET_PLATFORM" ]' in text

    def test_node_images_are_routed_by_their_declared_architecture(self) -> None:
        """Each node image has ONE platform, chosen by the manifest `architecture`.

        arm64 (the default) nodes build in the arm64 project, x86_64 nodes
        (red-raw-mezzanine: REDline is x86-64 only) in the amd64 project — so
        neither project ever pushes over the other's tag, and the platform is
        published to SSM for the provisioner to register the matching
        runtimePlatform / Lambda Architectures.
        """
        text = BUILDSPEC.read_text(encoding="utf-8")
        assert 'ARCHITECTURE=$(jq -r ".nodes[$i].architecture // \\"arm64\\"" "$MANIFEST")' in text
        assert 'if [ "$NODE_PLATFORM" != "$TARGET_PLATFORM" ]' in text
        assert 'docker build --platform "$NODE_PLATFORM"' in text
        assert '"$SSM_BASE/architecture"' in text
        # The old blanket skip must be gone, or x86 nodes would never build.
        assert 'if [ "$TARGET_PLATFORM" != "linux/arm64" ]' not in text

    def test_build_assets_are_fetched_only_from_the_granted_prefix(self) -> None:
        """A bring-your-own asset URI is refused unless it sits under the
        node-build-assets/ key prefix the build role is granted — so a wrong
        parameter fails with the rule stated, not with AccessDenied."""
        text = BUILDSPEC.read_text(encoding="utf-8")
        assert "s3://*/node-build-assets/*)" in text
        assert "--build-arg BUILD_ASSETS_DIR=.build-assets/$NODE_ID" in text
        assert "/build-assets/$ASSET_SSM_KEY" in text

    def test_a_cross_platform_base_image_is_refused(self) -> None:
        text = BUILDSPEC.read_text(encoding="utf-8")
        assert "match its dependents' platform" in text

    def test_no_line_continuation_is_followed_by_anything_but_a_newline(self) -> None:
        r"""A ``\`` must end its line, or it escapes a SPACE instead of the newline.

        ``bash -n`` accepts that — ``\<space>`` is valid syntax — so the command still
        runs, with the rest of the line silently collapsed into one argument. It cost a
        deployment: ``$BASE_BUILD_ARG \            -f "$CONTEXT/$DOCKERFILE"`` produced
        ``docker: 'docker buildx build' requires 1 argument`` after the three base images
        had already built and pushed, so the failure surfaced ~90 seconds in and named
        docker's argument count rather than the whitespace.
        """
        offenders = [
            (n, line)
            for n, line in enumerate(BUILDSPEC.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"\\[^\S\n]+\S", line)
        ]
        assert not offenders, (
            "these lines have a backslash that escapes a space rather than the newline, "
            f"so the arguments after it are lost at runtime: {offenders}"
        )


class TestImageManifest:
    """The shipped manifests derive, and the derivation carries the rules the buildspec
    used to re-check from the registry (platform vocabulary, base/dependent platform
    agreement, bases first). A bad manifest fails here, not a deployment."""

    @staticmethod
    def _entries():
        return load_image_registry().derive_image_entries(REPO_ROOT)

    def test_every_entry_declares_a_supported_platform(self) -> None:
        for entry in self._entries():
            assert entry.platform in ("linux/arm64", "linux/amd64"), entry.image_id

    def test_a_base_image_matches_its_dependents_platform(self) -> None:
        entries = self._entries()
        platforms = {f"{e.image_id}@{e.version}": e.platform for e in entries}
        for entry in entries:
            if not entry.base_image:
                continue
            assert entry.base_image in platforms, f"{entry.image_id} has an unknown base"
            assert platforms[entry.base_image] == entry.platform, (
                f"{entry.image_id} and its base {entry.base_image} declare different platforms"
            )

    def test_bases_come_before_the_images_built_from_them(self) -> None:
        seen: set[str] = set()
        for entry in self._entries():
            if entry.base_image:
                assert entry.base_image in seen, (
                    f"{entry.image_id}@{entry.version} is listed before its base "
                    f"{entry.base_image}; pass 1 resolves bases from what it has built so far"
                )
            seen.add(f"{entry.image_id}@{entry.version}")

    def test_the_amd64_stub_is_a_variant_of_the_arm64_one(self) -> None:
        """One source tree, two platforms, two identities — declared once."""
        by_id = {e.image_id: e for e in self._entries()}
        arm, x86 = by_id["audio-stub-serving"], by_id["audio-stub-serving-x86"]
        assert (arm.platform, x86.platform) == ("linux/arm64", "linux/amd64")
        assert arm.source_path == x86.source_path
        assert x86.source_image_id == "audio-stub-serving"


class TestStackWiring:
    def test_the_x86_project_exists_when_the_manifest_asks_for_one(self) -> None:
        app = App()
        stack = PipelineNodeBuildStack(
            app,
            "NodeBuild",
            props=_stack_props(),
            env={"account": "123456789012", "region": "us-east-1"},
        )
        # The shipped manifests declare an amd64 build (audio-stub-serving-x86, a
        # variant of audio-stub-serving),
        # so both projects must be present.
        assert stack.x86_image_build is not None
        template = assertions.Template.from_stack(stack)
        projects = template.find_resources("AWS::CodeBuild::Project")
        targets = {
            var["Value"]
            for props in projects.values()
            for var in props["Properties"]["Environment"]["EnvironmentVariables"]
            if var["Name"] == "TARGET_PLATFORM"
        }
        assert targets == {"linux/arm64", "linux/amd64"}

    def test_no_x86_project_when_nothing_declares_amd64(self, tmp_path) -> None:
        """An always-on second project would make every deployment pay for a
        privileged CodeBuild project and a deploy-time build producing nothing."""
        version_dir = tmp_path / "extensions" / "images" / "a" / "1.0.0"
        version_dir.mkdir(parents=True)
        (version_dir / "Dockerfile").write_text("FROM scratch\n")
        # No build.platform: the derivation must default it to arm64.
        (version_dir / "image-manifest.json").write_text(
            json.dumps(
                {
                    "image_id": "a",
                    "version": "1.0.0",
                    "name": "A",
                    "description": "test image",
                    "runtime": "python3.13",
                    "build": {},
                }
            ),
            encoding="utf-8",
        )
        assert (
            PipelineNodeBuildStack._manifest_declares_platform(str(tmp_path), "linux/amd64")
            is False
        )
        assert (
            PipelineNodeBuildStack._manifest_declares_platform(str(tmp_path), "linux/arm64") is True
        )

    def test_a_missing_manifest_is_not_a_failure(self, tmp_path) -> None:
        assert (
            PipelineNodeBuildStack._manifest_declares_platform(str(tmp_path), "linux/amd64")
            is False
        )

    def test_an_x86_container_node_alone_asks_for_the_x86_project(self, tmp_path) -> None:
        """No amd64 image, but a container node declaring architecture x86_64
        (red-raw-mezzanine) still needs the amd64 project to exist."""
        images = tmp_path / "extensions" / "images"
        images.mkdir(parents=True)
        (images / "image-manifest.json").write_text(
            json.dumps({"images": [{"image_id": "a", "version": "1.0.0"}]}), encoding="utf-8"
        )
        _write_node(tmp_path, "zip-node", "1.0.0", {"architecture": "x86_64"})
        _write_node(tmp_path, "arm-node", "1.0.0", {"packaging": "container"})
        _write_node(
            tmp_path,
            "red-raw-mezzanine",
            "1.0.0",
            {"packaging": "container", "architecture": "x86_64"},
        )
        assert (
            PipelineNodeBuildStack._manifest_declares_platform(str(tmp_path), "linux/amd64") is True
        )

    def test_a_zip_node_declaring_x86_does_not_create_the_x86_project(self, tmp_path) -> None:
        """Only CONTAINER nodes are built by the image projects; a zip node's
        architecture is the zip build's business."""
        _write_node(tmp_path, "z", "1.0.0", {"architecture": "x86_64"})
        assert (
            PipelineNodeBuildStack._manifest_declares_platform(str(tmp_path), "linux/amd64")
            is False
        )

    def test_every_project_description_fits_codebuilds_limit(self) -> None:
        """CodeBuild caps ``description`` at 255 characters and enforces it at DEPLOY.

        This is not hypothetical prose-tidying: both projects were rejected with "Max
        description length is 255" eight minutes into a deployment, rolling
        PipelineNodeBuildStack back and reporting a logical id rather than the sentence
        that had grown. Asserting the rendered value keeps that a synth-time failure.
        """
        app = App()
        stack = PipelineNodeBuildStack(
            app,
            "NodeBuild",
            props=_stack_props(),
            env={"account": "123456789012", "region": "us-east-1"},
        )
        template = assertions.Template.from_stack(stack)
        too_long = {
            logical_id: len(props["Properties"]["Description"])
            for logical_id, props in template.find_resources("AWS::CodeBuild::Project").items()
            if len(props["Properties"].get("Description", "")) > 255
        }
        assert not too_long, f"CodeBuild rejects descriptions over 255 chars: {too_long}"

    def test_each_placeholder_path_is_declared_exactly_once(self) -> None:
        """Two projects, one set of placeholders.

        A placeholder is per IMAGE and its SSM path carries no platform, while the arm64
        project's manifest read is not platform-filtered — so it already covers the amd64
        entries. If the second project seeded as well, the stack would declare the same
        ``parameter_name`` twice and CloudFormation would fail the deployment on a
        duplicate parameter, which reads as nothing to do with adding x86 support.
        """
        app = App()
        stack = PipelineNodeBuildStack(
            app,
            "NodeBuild",
            props=_stack_props(),
            env={"account": "123456789012", "region": "us-east-1"},
        )
        assert stack.x86_image_build is not None, "precondition: both projects exist"
        assert stack.x86_image_build.placeholder_parameters == []

        template = assertions.Template.from_stack(stack)
        names = [
            props["Properties"]["Name"]
            for props in template.find_resources("AWS::SSM::Parameter").values()
        ]
        duplicates = {name for name in names if names.count(name) > 1}
        assert not duplicates, f"these SSM parameter names are declared twice: {duplicates}"

        # And the amd64 image still gets one, since its consumer reads it the same way.
        assert any("audio-stub-serving-x86" in str(name) for name in names), (
            "the amd64 serving image has no placeholder; a deploy-time consumer of it "
            "would fail on a missing SSM parameter"
        )

    def test_the_x86_trigger_waits_for_the_placeholders(self) -> None:
        """Ordering, not just existence: if the build can start before the placeholders
        are written, CloudFormation may seed them AFTER the build published the real
        digest and strand the parameter on the placeholder permanently. That is the
        layer-ARN clobbering bug (LayerBuildStack._order_after_placeholders).
        """
        app = App()
        stack = PipelineNodeBuildStack(
            app,
            "NodeBuild",
            props=_stack_props(),
            env={"account": "123456789012", "region": "us-east-1"},
        )
        placeholders = stack.image_build.placeholder_parameters
        assert placeholders, "precondition: the arm64 project seeds placeholders"

        trigger_deps = {dep.node.id for dep in stack._x86_image_build_trigger.node.dependencies}
        missing = {p.node.id for p in placeholders} - trigger_deps
        assert not missing, f"x86 trigger is not ordered after these placeholders: {missing}"


def _stack_props():
    from stacks.pipeline_node_build_stack import PipelineNodeBuildStackProps

    return PipelineNodeBuildStackProps(
        environment="dev",
        resource_prefix="ml",
        repo_root_path=str(REPO_ROOT),
    )


class TestPublishedParameters:
    """The trigger checks exactly what the buildspec's pass 1 writes.

    Pass 1 builds ``image_registry.py --emit --for-nodes``: the images a pipeline node
    builds FROM. Model serving images (allin1, demucs, SAM, vLLM ...) are built later by
    a runtime install, so their parameters stay on the placeholder after a deploy. Found
    on a deployment: the check read every image and failed every update with "left its
    outputs on the seeded placeholder" for images this build never builds.
    """

    @staticmethod
    def _published(platform: str) -> set[str]:
        app = App()
        stack = Stack(app, "T", env={"account": "123456789012", "region": "us-east-1"})
        build = PipelineNodeImageBuild(
            stack,
            "Build",
            props=PipelineNodeImageBuildProps(
                resource_prefix="ml",
                environment="dev",
                repository=ecr.Repository(stack, "Images", repository_name="ml-dev-pipeline-nodes"),
                source_asset=s3_assets.Asset(stack, "Source", path=str(Path(__file__).parent)),
                target_platform=platform,
            ),
        )
        return set(build.published_parameter_names)

    @pytest.mark.parametrize("platform", ["linux/arm64", "linux/amd64"])
    def test_only_node_base_images_are_checked(self, platform) -> None:
        registry = load_image_registry()
        expected = {
            f"/ml/dev/pipeline-images/{e.image_id}/{e.version}/image-uri"
            for e in registry.node_base_entries(REPO_ROOT)
            if e.platform == platform
        }
        assert self._published(platform) == expected

    def test_model_serving_images_are_not_checked(self) -> None:
        published = self._published("linux/amd64") | self._published("linux/arm64")
        assert not [p for p in published if "/allin1-serving/" in p or "/demucs-serving/" in p]
