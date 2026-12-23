"""Every build trigger must wait outside Lambda's 15 minutes.

``PipelineNodeImageBuildX86Trigger`` failed a real test deploy with

    Timed out waiting for build ...; last known status IN_PROGRESS

and rolled back ``PipelineNodeBuildStack`` while the build itself went on to
finish. A synchronous trigger polls inside a single Lambda invocation, so
Lambda's 900 s ceiling is also a ceiling on the BUILD. The two image triggers
run a cold, uncached ``docker build``; the zip node build and the
pipeline-trigger build pip-install node dependencies — and on a cold test deployment
deploy the zip ``PipelineNodeBuildTrigger`` hit the identical 15-minute wall,
rolling back the stack and everything downstream (Audio/Onnx/Agents). So all
four triggers in this stack now wait via the Provider framework.

The regression this file guards is a quiet one: reverting any trigger to
``timeout_minutes`` synthesises and deploys fine, and only fails 15 minutes into
a cold deploy, on the deploy that has the most to build. So assert the waiter
directly.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constructs.edge.codebuild_trigger import ASYNC_WAIT_MAX_MINUTES
from stacks.pipeline_node_build_stack import (
    PipelineNodeBuildStack,
    PipelineNodeBuildStackProps,
)


def _image(root, image_id: str, *, platform: str | None) -> None:
    """One shared image at 1.0.0. ``platform`` None leaves the key out: the derivation
    must default it to arm64, as every pre-OI-6 manifest relies on."""
    version_dir = root / "extensions" / "images" / image_id / "1.0.0"
    version_dir.mkdir(parents=True)
    (version_dir / "Dockerfile").write_text("FROM scratch\n")
    build: dict[str, object] = {"dockerfile": "Dockerfile"}
    if platform is not None:
        build["platform"] = platform
    manifest = {
        "image_id": image_id,
        "version": "1.0.0",
        "name": image_id,
        "description": f"{image_id} test image",
        "runtime": "python3.13",
        "build": build,
    }
    (version_dir / "image-manifest.json").write_text(json.dumps(manifest))


def _repo_root(tmp_path, *, with_amd64: bool):
    """A minimal repo tree for the bundled source asset (no nodes, one or two images)."""
    (tmp_path / "extensions" / "nodes").mkdir(parents=True)
    _image(tmp_path, "onnx-runtime-base", platform=None)
    if with_amd64:
        _image(tmp_path, "audio-base", platform="linux/amd64")
    return str(tmp_path)


def _template(repo_root: str) -> Template:
    stack = PipelineNodeBuildStack(
        App(),
        "PipelineNodeBuildAsyncWait",
        props=PipelineNodeBuildStackProps(
            environment="dev",
            resource_prefix="ml2",
            repo_root_path=repo_root,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


@pytest.fixture
def arm64_only(tmp_path) -> Template:
    return _template(_repo_root(tmp_path, with_amd64=False))


@pytest.fixture
def both_platforms(tmp_path) -> Template:
    return _template(_repo_root(tmp_path, with_amd64=True))


def _handlers(template: Template) -> list[str]:
    return [
        resource["Properties"]["Handler"]
        for resource in template.find_resources("AWS::Lambda::Function").values()
        if "Handler" in resource.get("Properties", {})
    ]


class TestAsyncWaiters:
    """Every CodeBuild trigger in this stack waits via the framework.

    The triggers share one async provider (one ``on_event`` handler, one
    ``is_complete`` poller, one waiter state machine), so the assertion is on the
    custom resources: each must point at that async provider's service token.
    """

    @staticmethod
    def _async_token(template: Template) -> str:
        onevent = [
            lid
            for lid, r in template.find_resources("AWS::Lambda::Function").items()
            if "SharedCodeBuildTriggerAsync" in lid and "frameworkonEvent" in lid
        ]
        assert len(onevent) == 1, onevent
        return onevent[0]

    @classmethod
    def _async_triggers(cls, template: Template) -> int:
        token = cls._async_token(template)
        return sum(
            1
            for r in template.find_resources("AWS::CloudFormation::CustomResource").values()
            if "ProjectName" in r["Properties"] and token in str(r["Properties"]["ServiceToken"])
        )

    def test_the_arm64_trigger_waits_via_the_framework(self, arm64_only):
        """Three async triggers with no amd64 image: the arm64 image trigger plus
        the two zip triggers (node build + pipeline-trigger build)."""
        arm64_only.resource_count_is("AWS::StepFunctions::StateMachine", 1)
        assert _handlers(arm64_only).count("index.is_complete") == 1
        assert self._async_triggers(arm64_only) == 3

    def test_the_x86_trigger_waits_via_the_framework_too(self, both_platforms):
        """Four async triggers once the manifest declares an amd64 image.

        The x86 trigger is the one that actually failed first, so a fix that
        covered only the arm64 sibling would leave the reported deploy broken;
        the zip triggers then failed the cold test deploy the same way.
        """
        both_platforms.resource_count_is("AWS::StepFunctions::StateMachine", 1)
        assert self._async_triggers(both_platforms) == 4

    def test_no_trigger_polls_inside_a_lambda(self, both_platforms):
        """``index.handler`` is the synchronous entry point, and nothing in this
        stack uses it any more: the triggers run ``index.on_event`` +
        ``index.is_complete`` under the framework waiter."""
        assert _handlers(both_platforms).count("index.handler") == 0
        assert _handlers(both_platforms).count("index.on_event") == 1


class TestBuildTimeoutsStayUnderTheWaiter:
    def test_the_long_builds_get_the_raised_timeout(self, both_platforms):
        """Three projects get 50 minutes: both docker builds and the ZIP node build.

        The zip build used to sit at the 30-minute default, on the reasoning that
        pip-installing node dependencies stayed well inside it. It stopped being
        true: a cold the test-deployment deploy ended ``TIMED_OUT`` with the BUILD phase alone
        at 1700 s, because the project packages every buildable node version
        (derived from the manifests) and that grows with the catalog. Only the
        pipeline-trigger build — one small artifact — still takes 30.
        """
        timeouts = sorted(
            project["Properties"]["TimeoutInMinutes"]
            for project in both_platforms.find_resources("AWS::CodeBuild::Project").values()
            if "TimeoutInMinutes" in project.get("Properties", {})
        )
        assert timeouts.count(50) == 3, (
            f"expected two image builds and the zip node build at 50 minutes; got {timeouts}"
        )
        assert timeouts.count(30) == 1, (
            f"expected only the pipeline-trigger build to stay at 30; got {timeouts}"
        )

    def test_every_build_timeout_is_below_the_waiter(self, both_platforms):
        """A build must fail as a BUILD timeout, not as a deploy-time wait timeout.

        If the waiter expired first, the stack would roll back reporting "timed
        out waiting" for a build that was still running — indistinguishable from
        the bug being fixed here.
        """
        for project in both_platforms.find_resources("AWS::CodeBuild::Project").values():
            timeout = project["Properties"].get("TimeoutInMinutes")
            if timeout is not None:
                assert timeout < ASYNC_WAIT_MAX_MINUTES


class TestImageTriggersReadTheirOutputsBack:
    """Each image trigger reads back only the image-uri parameters its build writes.

    Pass 1 of the buildspec builds ``image_registry.py --emit --for-nodes``: the images a
    pipeline node builds FROM, for the project's platform. This tree has images and no
    node, so the build writes none and the triggers check none. Checking every manifest
    image failed every deploy on a real tree: model serving images are built later by a
    runtime install, so their parameters stay on the placeholder.
    """

    @staticmethod
    def _by_logical_id(template: Template) -> dict[str, dict]:
        return {
            lid: r["Properties"]
            for lid, r in template.find_resources("AWS::CloudFormation::CustomResource").items()
            if "ProjectName" in r["Properties"]
        }

    def test_images_no_node_builds_from_are_not_checked(self, both_platforms):
        triggers = self._by_logical_id(both_platforms)
        (arm,) = [
            p for lid, p in triggers.items() if lid.startswith("PipelineNodeImageBuildTrigger")
        ]
        (x86,) = [
            p for lid, p in triggers.items() if lid.startswith("PipelineNodeImageBuildX86Trigger")
        ]
        # No node builds from these images, so the build writes neither parameter.
        assert arm.get("PostconditionParameters", []) == []
        assert x86.get("PostconditionParameters", []) == []

    def test_every_checked_parameter_is_seeded(self, both_platforms):
        seeded = {
            r["Properties"]["Name"]
            for r in both_platforms.find_resources("AWS::SSM::Parameter").values()
        }
        for props in self._by_logical_id(both_platforms).values():
            for name in props.get("PostconditionParameters", []):
                assert name in seeded
