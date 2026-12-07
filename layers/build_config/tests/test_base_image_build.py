"""Base container images: registry integrity, build ordering, and hash coverage.

A base image is a shared runtime with no handler and no
model, derived from ``extensions/images/<id>/<version>/image-manifest.json`` and built BEFORE the node images that
declare it. Three things have to hold, and each of them fails silently if it does not:

**Ordering.** Pass 2 pins each node to the digest pass 1 just pushed. Reversed, a node
builds against whatever tag happened to already be in ECR.

**Hash coverage, both levels.** A base bakes in the shared Python trees, and a node
bakes in the base. If either link is missing from the source hash, the rebuild is
skipped and the image keeps running the old copy — no error anywhere. This is the same
failure ``medialake_node_core`` was already in, one level up.

**Registry parity.** A Dockerfile that declares ``ARG BASE_IMAGE`` gets that value from
its manifest entry. If the two disagree, Docker either substitutes an empty string into
``FROM`` or ignores an argument nobody reads.

What these tests do NOT and cannot cover: that the image builds, that the aarch64
onnxruntime wheel loads, or that a session runs. No ARM64 host or Docker daemon is
available here. The Dockerfile's own post-install ``import onnxruntime`` + provider
assertion is what catches those, at build time in CodeBuild.

"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

BUILD_CONFIG = Path(__file__).resolve().parent.parent
REPO_ROOT = BUILD_CONFIG.parent.parent
IMAGES_BUILDSPEC = BUILD_CONFIG / "buildspec-pipeline-node-images.yml"
BUILD_CONFIG = REPO_ROOT / "layers" / "build_config"
SHARED_PYTHON_ROOT = REPO_ROOT / "layers" / "node-middleware-python" / "python"

_COPY_SHARED = re.compile(
    r"^\s*COPY\s+layers/node-middleware-python/python/([A-Za-z0-9_.-]+)", re.MULTILINE
)


@pytest.fixture(scope="module")
def build_blocks() -> list[str]:
    """The build phase's command blocks, in order."""
    spec = yaml.safe_load(IMAGES_BUILDSPEC.read_text(encoding="utf-8"))
    return [
        cmd if isinstance(cmd, str) else repr(cmd) for cmd in spec["phases"]["build"]["commands"]
    ]


@pytest.fixture(scope="module")
def image_manifest() -> dict:
    """The derived image build document — what pass 1 reads from /tmp at build time.
    There is no registry file; ``extensions/images/<id>/<version>/image-manifest.json``
    is the declaration (see ``image_registry.py``)."""
    if str(BUILD_CONFIG) not in sys.path:
        sys.path.insert(0, str(BUILD_CONFIG))
    import image_registry

    return image_registry.emit_image_manifest(REPO_ROOT)


@pytest.fixture(scope="module")
def node_manifest() -> dict:
    """The derived build document — there is no registry file to read."""
    if str(BUILD_CONFIG) not in sys.path:
        sys.path.insert(0, str(BUILD_CONFIG))
    import node_registry

    return node_registry.emit_build_manifest(REPO_ROOT)


class TestTheImageRegistry:
    def test_the_manifest_exists_and_lists_images(self, image_manifest: dict) -> None:
        assert image_manifest.get("images"), "no image manifests derive under extensions/images/"

    def test_the_onnx_runtime_base_is_registered(self, image_manifest: dict) -> None:
        ids = {img["image_id"] for img in image_manifest["images"]}
        assert "onnx-runtime-base" in ids

    def test_every_entry_has_the_fields_the_buildspec_reads(self, image_manifest: dict) -> None:
        """``image_id``/``version``/``source_path`` are read with ``jq -r``, which
        yields the string ``"null"`` for a missing key rather than failing — so a
        typo'd field name becomes a build context path of ``null``."""
        for img in image_manifest["images"]:
            for field in ("image_id", "version", "source_path"):
                assert img.get(field), f"{img} is missing {field}"

    def test_every_source_path_and_dockerfile_exists(self, image_manifest: dict) -> None:
        for img in image_manifest["images"]:
            context = REPO_ROOT / img["source_path"]
            assert context.is_dir(), f"missing build context {context}"
            dockerfile = context / img.get("dockerfile", "Dockerfile")
            assert dockerfile.is_file(), f"missing Dockerfile {dockerfile}"

    def test_the_source_path_carries_the_version_it_declares(self, image_manifest: dict) -> None:
        """The directory layout is ``{image_id}/{version}``, and the buildspec tags
        from the manifest ``version`` while building from ``source_path``. If they
        disagree, the pushed tag names a version whose source is somewhere else."""
        for img in image_manifest["images"]:
            assert img["source_path"].endswith(f"/{img['version']}"), img

    def test_image_ids_and_versions_are_unique(self, image_manifest: dict) -> None:
        """A duplicate would be built twice and whichever landed second would
        silently win the tag — and the digest dependents pinned to would depend on
        loop order."""
        keys = [(img["image_id"], img["version"]) for img in image_manifest["images"]]
        assert len(keys) == len(set(keys)), f"duplicate entries in {keys}"

    def test_an_image_id_is_safe_in_an_ecr_tag_and_an_ssm_name(self, image_manifest: dict) -> None:
        for img in image_manifest["images"]:
            tag = f"{img['image_id']}-{img['version']}"
            assert re.fullmatch(r"[A-Za-z0-9._-]+", tag), tag


class TestBaseImagesAreBuiltBeforeNodeImages:
    def test_the_build_phase_has_a_base_pass_and_a_node_pass(self, build_blocks: list[str]) -> None:
        assert len(build_blocks) >= 2, (
            "expected a base-image pass and a node-image pass in the build phase"
        )

    def test_the_base_pass_comes_first(self, build_blocks: list[str]) -> None:
        """Not an optimisation — pass 2 resolves each node's base to the digest
        pass 1 pushed. Reversed, a node builds on a stale tag."""
        base_index = next(
            i for i, block in enumerate(build_blocks) if "image-manifest.json" in block
        )
        node_index = next(
            i
            for i, block in enumerate(build_blocks)
            if "pipeline-node-manifest.json" in block
            and "base_image" in block  # /tmp/pipeline-node-manifest.json, derived
        )
        assert base_index < node_index

    def test_the_base_pass_writes_a_reference_file_the_node_pass_reads(
        self, build_blocks: list[str]
    ) -> None:
        """A file rather than a shell variable, so the mapping survives however the
        command blocks are split — CodeBuild runs each as its own shell."""
        base_block, node_block = build_blocks[0], build_blocks[1]
        assert "BASE_REFS=" in base_block
        assert '>> "$BASE_REFS"' in base_block
        assert "BASE_REFS=" in node_block
        assert "$BASE_REFS" in node_block

    def test_a_skipped_base_still_publishes_its_reference(self, build_blocks: list[str]) -> None:
        """An unchanged base is the COMMON case. If the skip path did not emit the
        stored URI, every dependent node would fail to build whenever the base was
        cached — which is most builds."""
        base_block = build_blocks[0]
        skip_section = base_block.split("skipping rebuild", 1)[1].split("continue", 1)[0]
        assert "$BASE_REFS" in skip_section, (
            "the base-image skip path must append the stored image-uri to BASE_REFS"
        )
        assert "STORED_BASE_URI" in skip_section

    def test_the_base_pass_derives_its_manifest(self, build_blocks: list[str]) -> None:
        """No registry file: pass 1 derives the list from the per-version manifests."""
        assert "image_registry.py --emit" in build_blocks[0]
        assert "extensions/images/image-manifest.json" not in build_blocks[0]

    def test_the_base_pass_tolerates_a_tree_with_no_images(self, build_blocks: list[str]) -> None:
        """A checkout with no base images must still build node images."""
        assert """if [ "$(jq '.images | length' "$IMAGE_MANIFEST")" = "0" ]""" in build_blocks[0]

    def test_the_base_reference_file_is_truncated_at_the_start(
        self, build_blocks: list[str]
    ) -> None:
        """CodeBuild can reuse a container between builds. A stale /tmp file would
        let a node pin to a digest from a PREVIOUS build's base image."""
        assert ': > "$BASE_REFS"' in build_blocks[0]


class TestBaseImagesArePushedAndPinnedLikeNodeImages:
    def test_the_base_is_tagged_id_dash_version(self, build_blocks: list[str]) -> None:
        """'pushed as onnx-runtime-base-{version}'."""
        assert 'BASE_TAG="$IMAGE_ID-$IMAGE_VERSION"' in build_blocks[0]

    def test_the_base_also_gets_an_immutable_content_addressed_tag(
        self, build_blocks: list[str]
    ) -> None:
        assert "BASE_TAG_IMMUTABLE=" in build_blocks[0]
        assert "BASE_SHA12" in build_blocks[0]

    def test_the_reference_handed_to_dependents_is_digest_pinned(
        self, build_blocks: list[str]
    ) -> None:
        """A tag would let a later base build change what a node was built on
        after the fact — the class of problem digests exist to remove."""
        assert 'BASE_URI="$ECR_REPO_URI@$BASE_DIGEST"' in build_blocks[0]

    def test_the_base_is_built_for_the_platform_its_manifest_entry_declares(
        self, build_blocks: list[str]
    ) -> None:
        """Was `--platform linux/arm64`, hardcoded, until an x86 GPU serving image
        (demucs) had to be built from the same pass. The platform now comes from the
        manifest entry, so this asserts the variable is what reaches docker rather than a
        literal — a hardcoded platform here silently produces an image of the wrong
        architecture, which deploys cleanly and then fails every cold start with an
        exec-format error."""
        base_block = build_blocks[0]
        docker_build = base_block.split("docker build", 1)[1]
        assert '--platform "$IMAGE_PLATFORM"' in docker_build
        assert "--platform linux/arm64" not in docker_build

    def test_a_base_and_its_dependents_must_agree_on_platform(
        self, build_blocks: list[str]
    ) -> None:
        """The pass refuses a mismatch rather than building it. Same failure mode as
        above, but one step removed: an arm64 base under an amd64 dependent."""
        base_block = build_blocks[0]
        assert "$IMAGE_BASE_PLATFORM" in base_block
        assert "A base must" in base_block

    def test_the_base_records_a_source_hash_in_ssm(self, build_blocks: list[str]) -> None:
        """Without a stored hash there is no skip, and the base rebuilds on every
        build — which would rebuild every dependent too, via the --extra-path."""
        assert "$BASE_SSM/source-hash" in build_blocks[0]

    def test_base_ssm_paths_do_not_collide_with_node_paths(self, build_blocks: list[str]) -> None:
        """``pipeline-images`` vs ``pipeline-nodes``: a shared prefix would let a
        base image whose id matched a node id overwrite that node's image-uri."""
        assert "pipeline-images/" in build_blocks[0]
        assert "pipeline-nodes/" in build_blocks[1]


@pytest.fixture(scope="module")
def base_hashed_trees(build_blocks: list[str]) -> set[str]:
    """The shared trees the BASE pass feeds into its hash."""
    return set(
        re.findall(
            r"--extra-path\s+\"?\$CODEBUILD_SRC_DIR/layers/node-middleware-python/python/([A-Za-z0-9_.-]+)",
            build_blocks[0],
        )
    )


@pytest.fixture(scope="module")
def base_copied_trees(image_manifest: dict) -> set[str]:
    """Every shared tree any BASE Dockerfile bakes into its image."""
    trees: set[str] = set()
    for img in image_manifest["images"]:
        dockerfile = REPO_ROOT / img["source_path"] / img.get("dockerfile", "Dockerfile")
        trees.update(_COPY_SHARED.findall(dockerfile.read_text(encoding="utf-8")))
    return trees


@pytest.fixture(scope="module")
def container_nodes(node_manifest: dict) -> list[dict]:
    """Container-packaged node manifest entries."""
    return [n for n in node_manifest["nodes"] if n.get("packaging") == "container"]


class TestTheHashCoversTheBaseImagesOwnBakedTrees:
    def test_base_dockerfiles_copy_shared_trees_at_all(self, base_copied_trees: set[str]) -> None:
        """Guard the guard — otherwise the parity assertion passes vacuously."""
        assert base_copied_trees, (
            "no base Dockerfile COPYs layers/node-middleware-python/python/*; either "
            "the convention changed or this test is now vacuous"
        )

    def test_every_tree_a_base_bakes_in_is_hashed(
        self, base_copied_trees: set[str], base_hashed_trees: set[str]
    ) -> None:
        missing = sorted(base_copied_trees - base_hashed_trees)
        assert not missing, (
            f"shared tree(s) {missing} are COPY'd into a BASE image but are not "
            "passed as --extra-path in the base pass. A change to them leaves the "
            "hash unchanged, the base rebuild is skipped, and every dependent node "
            "keeps running an image built on the stale base — with no error."
        )

    def test_every_shared_tree_on_disk_is_hashed_by_the_base_pass(
        self, base_hashed_trees: set[str]
    ) -> None:
        on_disk = {
            path.name
            for path in SHARED_PYTHON_ROOT.iterdir()
            if path.is_dir() and not path.name.startswith((".", "__"))
        }
        assert on_disk <= base_hashed_trees, (
            f"shared package(s) {sorted(on_disk - base_hashed_trees)} are not in the "
            "base image hash"
        )


class TestANodesBaseImageParticipatesInItsHash:
    def test_the_node_pass_adds_the_base_source_as_an_extra_path(
        self, build_blocks: list[str]
    ) -> None:
        """This is the link that makes a base bump propagate. The design calls for it
        explicitly, 'exactly as it already does for layers/node-middleware-python'."""
        node_block = build_blocks[1]
        assert "BASE_EXTRA_PATH_ARGS" in node_block
        assert "--extra-path $CODEBUILD_SRC_DIR/$BASE_SRC" in node_block

    def test_the_extra_path_variable_reaches_the_hash_call(self, build_blocks: list[str]) -> None:
        """Set-but-unused would be the worst outcome: it reads as handled."""
        node_block = build_blocks[1]
        hash_call = node_block.split("detect_pipeline_node_change.py", 1)[1].split(")", 1)[0]
        assert "$BASE_EXTRA_PATH_ARGS" in hash_call

    def test_the_base_source_path_is_resolved_from_the_registry_not_guessed(
        self, build_blocks: list[str]
    ) -> None:
        """Deriving the path from the id string would break the moment a base image
        lives anywhere other than extensions/images/{id}/{version}."""
        assert "BASE_SRC=$(jq" in build_blocks[1]
        assert "$IMAGE_MANIFEST" in build_blocks[1]

    def test_an_unresolvable_base_fails_the_build(self, build_blocks: list[str]) -> None:
        """An empty BASE_IMAGE would expand to `--build-arg BASE_IMAGE=`, which
        Docker accepts and then fails on with a message about an invalid reference
        format that names neither the node nor the manifest."""
        node_block = build_blocks[1]
        assert 'if [ -z "$BASE_IMAGE_URI" ]' in node_block
        assert "exit 1" in node_block.split('if [ -z "$BASE_IMAGE_URI" ]', 1)[1][:800]

    def test_the_build_arg_is_only_passed_when_a_base_is_declared(
        self, build_blocks: list[str]
    ) -> None:
        """Existing container nodes have no ``ARG BASE_IMAGE``; Docker warns on an
        unconsumed build arg, and a warning per node per build trains people to
        ignore the log."""
        node_block = build_blocks[1]
        assert 'BASE_BUILD_ARG=""' in node_block
        assert 'if [ -n "$BASE_IMAGE_SPEC" ]' in node_block

    def test_the_build_arg_variable_reaches_the_docker_build(self, build_blocks: list[str]) -> None:
        # Node images build for the platform their manifest's `build.architecture`
        # declares ($NODE_PLATFORM: arm64 by default, amd64 for red-raw-mezzanine),
        # so the node pass is platform-aware too; the base build-arg must still reach
        # the docker build.
        node_block = build_blocks[1]
        docker_build = node_block.split('docker build --platform "$NODE_PLATFORM"', 1)[1]
        assert "$BASE_BUILD_ARG" in docker_build.split("$CODEBUILD_SRC_DIR", 1)[0]


class TestNodeManifestAndDockerfileAgreeAboutTheBase:
    def test_every_declared_base_image_exists_in_the_registry(
        self, container_nodes: list[dict], image_manifest: dict
    ) -> None:
        known = {f"{img['image_id']}@{img['version']}" for img in image_manifest["images"]}
        for node in container_nodes:
            spec = node.get("base_image")
            if spec:
                assert spec in known, (
                    f"node {node['node_id']}@{node['version']} declares base_image "
                    f"{spec!r}, which no extensions/images/<id>/<version>/image-manifest.json declares. "
                    f"Registered: {sorted(known)}"
                )

    def test_a_declared_base_image_uses_the_id_at_version_form(
        self, container_nodes: list[dict]
    ) -> None:
        """The buildspec splits on ``@`` to recover the id and version."""
        for node in container_nodes:
            spec = node.get("base_image")
            if spec:
                assert spec.count("@") == 1, f"{node['node_id']}: {spec!r}"

    def test_a_dockerfile_taking_arg_base_image_has_a_manifest_base_image(
        self, container_nodes: list[dict]
    ) -> None:
        """Without the manifest entry, BASE_IMAGE is never passed and ``FROM
        ${BASE_IMAGE}`` resolves to an empty reference."""
        for node in container_nodes:
            dockerfile = REPO_ROOT / node["source_path"] / node.get("dockerfile", "Dockerfile")
            if not dockerfile.is_file():
                continue
            text = dockerfile.read_text(encoding="utf-8")
            if re.search(r"^\s*ARG\s+BASE_IMAGE", text, re.MULTILINE):
                assert node.get("base_image"), (
                    f"{node['node_id']}@{node['version']}: Dockerfile declares "
                    "ARG BASE_IMAGE but the manifest entry has no base_image, so the "
                    "build arg is never passed and FROM resolves to an empty reference"
                )

    def test_a_manifest_base_image_is_actually_consumed_by_the_dockerfile(
        self, container_nodes: list[dict]
    ) -> None:
        """The reverse: a manifest base_image with no ``ARG BASE_IMAGE`` means the
        node is pinned to a base it does not build on, and the --extra-path makes it
        rebuild on every base bump for no reason."""
        for node in container_nodes:
            spec = node.get("base_image")
            if not spec:
                continue
            dockerfile = REPO_ROOT / node["source_path"] / node.get("dockerfile", "Dockerfile")
            text = dockerfile.read_text(encoding="utf-8")
            assert re.search(r"^\s*ARG\s+BASE_IMAGE", text, re.MULTILINE), (
                f"{node['node_id']}@{node['version']}: manifest declares base_image "
                f"{spec!r} but the Dockerfile has no 'ARG BASE_IMAGE'"
            )

    def test_arg_base_image_is_declared_before_the_from_that_uses_it(
        self, container_nodes: list[dict]
    ) -> None:
        """The design states this explicitly, and it is a real Docker rule: an ARG used
        in FROM must be declared BEFORE it. Declared after, Docker substitutes an
        empty string and the error names neither the ARG nor the manifest."""
        for node in container_nodes:
            dockerfile = REPO_ROOT / node["source_path"] / node.get("dockerfile", "Dockerfile")
            if not dockerfile.is_file():
                continue
            text = dockerfile.read_text(encoding="utf-8")
            arg_match = re.search(r"^\s*ARG\s+BASE_IMAGE", text, re.MULTILINE)
            from_match = re.search(r"^\s*FROM\s+\$\{?BASE_IMAGE\}?", text, re.MULTILINE)
            if from_match is None:
                continue
            assert arg_match is not None, (
                f"{node['node_id']}: 'FROM ${{BASE_IMAGE}}' with no ARG declaration"
            )
            assert arg_match.start() < from_match.start(), (
                f"{node['node_id']}: 'ARG BASE_IMAGE' must appear before "
                "'FROM ${BASE_IMAGE}' or Docker substitutes an empty string"
            )


class TestAnImageMayDeriveFromAnEarlierImageInTheSameManifest:
    """How ``onnx-inference`` gets the runtime without re-resolving it."""

    def test_the_inference_image_is_registered_and_derives_from_the_base(
        self, image_manifest: dict
    ) -> None:
        entry = next(img for img in image_manifest["images"] if img["image_id"] == "onnx-inference")
        assert entry["base_image"] == "onnx-runtime-base@1.0.0"

    def test_a_base_image_reference_appears_earlier_in_the_manifest(
        self, image_manifest: dict
    ) -> None:
        """The base pass resolves a reference from entries processed SO FAR, so
        manifest order IS build order.

        Enforced here rather than left to whoever edits the file, because
        resolve-from-what-exists-yet is a rule that reads as working right up until
        someone reorders two entries — and then fails in CodeBuild, not in review.
        """
        seen: set[str] = set()
        for img in image_manifest["images"]:
            spec = img.get("base_image")
            if spec:
                assert spec in seen, (
                    f"image {img['image_id']}@{img['version']} declares base_image "
                    f"{spec!r}, which does not appear EARLIER in the manifest. The "
                    "base pass builds in list order and resolves only what it has "
                    "already built."
                )
            seen.add(f"{img['image_id']}@{img['version']}")

    def test_every_declared_base_image_is_itself_registered(self, image_manifest: dict) -> None:
        known = {f"{img['image_id']}@{img['version']}" for img in image_manifest["images"]}
        for img in image_manifest["images"]:
            spec = img.get("base_image")
            if spec:
                assert spec in known, f"{img['image_id']} -> unknown base {spec!r}"

    def test_no_image_declares_itself_as_its_base(self, image_manifest: dict) -> None:
        for img in image_manifest["images"]:
            assert img.get("base_image") != f"{img['image_id']}@{img['version']}"

    def test_the_base_pass_resolves_and_passes_a_base_for_an_image_entry(
        self, build_blocks: list[str]
    ) -> None:
        base_block = build_blocks[0]
        assert "IMAGE_BASE_SPEC" in base_block
        assert "IMAGE_BASE_BUILD_ARG" in base_block
        # Split on the platform-aware form: the base pass stopped hardcoding
        # linux/arm64 when an x86 serving image had to come out of the same pass.
        docker_build = base_block.split('docker build --platform "$IMAGE_PLATFORM"', 1)[1]
        assert "$IMAGE_BASE_BUILD_ARG" in docker_build.split("$CODEBUILD_SRC_DIR", 1)[0]

    def test_an_image_entrys_base_participates_in_its_hash(self, build_blocks: list[str]) -> None:
        """Same propagation rule as for nodes, one level up: without it, a base fix
        leaves onnx-inference's hash unchanged and the rebuild is skipped."""
        base_block = build_blocks[0]
        hash_call = base_block.split("detect_pipeline_node_change.py", 1)[1].split(")", 1)[0]
        assert "$IMAGE_BASE_EXTRA_PATH" in hash_call

    def test_an_unbuilt_base_fails_the_build_with_the_ordering_reason(
        self, build_blocks: list[str]
    ) -> None:
        base_block = build_blocks[0]
        assert 'if [ -z "$IMAGE_BASE_URI" ]' in base_block
        failure = base_block.split('if [ -z "$IMAGE_BASE_URI" ]', 1)[1][:600]
        assert "orders bases first" in failure, "the error should say what to do about it"
        assert "exit 1" in failure


class TestTheInferenceImageCarriesAHandlerAndNoModel:
    """'One image serving every model'."""

    def test_the_inference_dockerfile_declares_a_cmd(self, image_manifest: dict) -> None:
        """Unlike the base, this one IS runnable."""
        entry = next(img for img in image_manifest["images"] if img["image_id"] == "onnx-inference")
        text = (REPO_ROOT / entry["source_path"] / "Dockerfile").read_text(encoding="utf-8")
        assert 'CMD ["handler.handler"]' in text

    def test_the_inference_dockerfile_declares_arg_before_from(self, image_manifest: dict) -> None:
        entry = next(img for img in image_manifest["images"] if img["image_id"] == "onnx-inference")
        text = (REPO_ROOT / entry["source_path"] / "Dockerfile").read_text(encoding="utf-8")
        arg = re.search(r"^\s*ARG\s+BASE_IMAGE", text, re.MULTILINE)
        frm = re.search(r"^\s*FROM\s+\$\{?BASE_IMAGE\}?", text, re.MULTILINE)
        assert arg is not None and frm is not None
        assert arg.start() < frm.start()

    def test_the_inference_image_does_not_reinstall_the_runtime(self, image_manifest: dict) -> None:
        """Re-installing onnxruntime here would defeat the base and let the two
        drift — including drifting the pin the reference vectors were measured on."""
        entry = next(img for img in image_manifest["images"] if img["image_id"] == "onnx-inference")
        text = (REPO_ROOT / entry["source_path"] / "Dockerfile").read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
        assert "pip install" not in code
        assert "onnxruntime" not in code

    def test_no_model_id_is_baked_into_the_inference_image(self, image_manifest: dict) -> None:
        """A model constant would make 'adding a model is one registry entry' false."""
        entry = next(img for img in image_manifest["images"] if img["image_id"] == "onnx-inference")
        source_dir = REPO_ROOT / entry["source_path"]
        for path in [*source_dir.rglob("*.py"), source_dir / "Dockerfile"]:
            if "tests" in path.parts:
                continue
            assert "dinov2" not in path.read_text(encoding="utf-8").lower(), path


# ---------------------------------------------------------------------------
# Base-image lock (container-base-image-lock)
# ---------------------------------------------------------------------------

#: Per pass: (Dockerfile path, platform, resolved internal base URI, built image tag).
_PASS_VARS = {
    0: (
        '"$IMAGE_CONTEXT/$IMAGE_DOCKERFILE"',
        '"$IMAGE_PLATFORM"',
        "IMAGE_BASE_URI",
        '"$ECR_REPO_URI:$BASE_TAG"',
    ),
    1: (
        '"$CONTEXT/$DOCKERFILE"',
        '"$NODE_PLATFORM"',
        "BASE_IMAGE_URI",
        '"$ECR_REPO_URI:$TAG_VERSION"',
    ),
}


def _hash_call(block: str) -> str:
    """The ``detect_pipeline_node_change.py`` invocation, up to its closing ``)``."""
    start = block.index("detect_pipeline_node_change.py")
    return block[start : block.index(")", start)]


def _flat(text: str) -> str:
    """Shell line continuations joined, whitespace collapsed."""
    return " ".join(text.replace("\\\n", " ").split())


@pytest.mark.parametrize("pass_index", [0, 1], ids=["base-pass", "node-pass"])
class TestEveryImageIsBuiltOnItsLockedBase:
    """Each pass pins every external FROM through ``base_image_lock.py`` and makes the
    pins part of the hash, so a lock refresh rebuilds what it moved."""

    def test_a_pin_file_with_a_constant_name_is_written_before_the_hash(
        self, build_blocks: list[str], pass_index: int
    ) -> None:
        block = build_blocks[pass_index]
        dockerfile, _, _, _ = _PASS_VARS[pass_index]
        assert 'PIN_FILE="$PIN_DIR/base-image-pins.txt"' in block
        flat = _flat(block)
        assert f'base_image_lock.py write-pin-file {dockerfile} "$PIN_FILE"' in flat
        assert flat.index("write-pin-file") < flat.index("detect_pipeline_node_change.py")

    def test_the_pin_file_and_the_middleware_requirements_are_hashed(
        self, build_blocks: list[str], pass_index: int
    ) -> None:
        call = _hash_call(build_blocks[pass_index])
        assert '--extra-path "$PIN_FILE"' in call
        assert (
            '--extra-path "$CODEBUILD_SRC_DIR/layers/node-middleware-python/requirements.txt"'
            in call
        )

    def test_the_internal_base_comes_from_the_resolved_uri(
        self, build_blocks: list[str], pass_index: int
    ) -> None:
        """A dependent hashes its base's resolved DIGEST, not just its source: a base
        can now rebuild with no source change (its pin moved)."""
        block = build_blocks[pass_index]
        _, _, var, _ = _PASS_VARS[pass_index]
        assert f'${{{var}:+--internal-base "${var}"}}' in block
        # Reset at the top of each iteration, before it is resolved.
        assert block.index(f'{var}=""') < block.index(f"{var}=$(awk")

    def test_materialize_runs_after_login_and_before_docker_build(
        self, build_blocks: list[str], pass_index: int
    ) -> None:
        flat = _flat(build_blocks[pass_index])
        dockerfile, platform, _, _ = _PASS_VARS[pass_index]
        call = f"base_image_lock.py materialize {dockerfile} --platform {platform}"
        assert call in flat
        assert flat.index(call) < flat.index("docker build --platform")
        if pass_index == 0:
            assert flat.index('docker login --username AWS --password-stdin "$REG"') < flat.index(
                call
            )

    def test_verify_built_on_runs_after_docker_build(
        self, build_blocks: list[str], pass_index: int
    ) -> None:
        flat = _flat(build_blocks[pass_index])
        dockerfile, _, _, tag = _PASS_VARS[pass_index]
        call = f"base_image_lock.py verify-built-on {dockerfile} {tag}"
        assert call in flat
        assert flat.index("docker build --platform") < flat.index(call) < flat.index("docker push")

    def test_docker_build_never_pulls(self, build_blocks: list[str], pass_index: int) -> None:
        """``--pull`` would re-resolve the tag and ignore the locally tagged pin."""
        flat = _flat(build_blocks[pass_index])
        builds = [part.split(" docker ")[0] for part in flat.split("docker build ")[1:]]
        assert builds
        assert not any("--pull" in b for b in builds)
