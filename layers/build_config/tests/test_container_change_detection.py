"""Container-node change detection must hash everything the image bakes in.

The invariant: **every shared source tree a Dockerfile ``COPY``s must appear as an
``--extra-path`` in the container buildspec's hash call.**

This is the failure the test exists for, and it is silent in the worst way. If a
tree is baked into the image but absent from the hash, then changing it leaves the
hash unchanged → the rebuild is skipped → every container node keeps running the
OLD copy of the shared code already inside its image. Nothing errors. The node's
own ``src/`` would have to change by coincidence for the fix to ship, and the
symptom shows up later as a shared-code fix that "didn't deploy".

``medialake_node_core`` was in exactly that state: every container Dockerfile
copied it, and the buildspec hashed only ``node_middleware``.

Zip nodes are deliberately NOT covered by this rule: they receive the shared code
as a Lambda **layer** (``NODE_MIDDLEWARE_PYTHON_LAYER_ARN``), not baked into the
handler zip, so a middleware change updates the layer version rather than the
node artifact.

"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

BUILD_CONFIG = Path(__file__).resolve().parent.parent
REPO_ROOT = BUILD_CONFIG.parent.parent
IMAGES_BUILDSPEC = BUILD_CONFIG / "buildspec-pipeline-node-images.yml"
ZIP_BUILDSPEC = BUILD_CONFIG / "buildspec-pipeline-nodes.yml"
SHARED_PYTHON_ROOT = REPO_ROOT / "layers" / "node-middleware-python" / "python"

#: ``COPY layers/node-middleware-python/python/<tree> ${LAMBDA_TASK_ROOT}/<tree>``
_COPY_SHARED = re.compile(
    r"^\s*COPY\s+layers/node-middleware-python/python/([A-Za-z0-9_.-]+)", re.MULTILINE
)
#: ``COPY layers/node-middleware-python/requirements.txt /tmp/…``
_COPY_SHARED_FILE = re.compile(
    r"^\s*COPY\s+layers/node-middleware-python/([A-Za-z0-9_.-]+\.txt)\s", re.MULTILINE
)


def _commands(spec: dict, phase: str) -> str:
    return "\n".join(
        cmd if isinstance(cmd, str) else repr(cmd)
        for cmd in (spec.get("phases", {}).get(phase, {}).get("commands") or [])
    )


@pytest.fixture(scope="module")
def images_build_commands() -> str:
    with IMAGES_BUILDSPEC.open("r", encoding="utf-8") as fh:
        return _commands(yaml.safe_load(fh), "build")


@pytest.fixture(scope="module")
def hashed_trees(images_build_commands: str) -> set[str]:
    """The shared trees the container buildspec feeds into the hash."""
    return set(
        re.findall(
            r"--extra-path\s+\"?\$CODEBUILD_SRC_DIR/layers/node-middleware-python/python/([A-Za-z0-9_.-]+)",
            images_build_commands,
        )
    )


@pytest.fixture(scope="module")
def copied_trees() -> set[str]:
    """Every shared tree any container Dockerfile bakes into its image."""
    trees: set[str] = set()
    for dockerfile in (REPO_ROOT / "extensions" / "nodes").rglob("Dockerfile*"):
        trees.update(_COPY_SHARED.findall(dockerfile.read_text(encoding="utf-8")))
    return trees


class TestHashCoversEveryBakedTree:
    def test_dockerfiles_copy_shared_trees_at_all(self, copied_trees):
        """Guard the guard: if the COPY convention changed, the parity assertion
        below would pass vacuously against an empty set."""
        assert copied_trees, (
            "No Dockerfile COPY of layers/node-middleware-python/python/* was found. "
            "Either the container nodes stopped baking shared code in (in which case "
            "delete this test) or the COPY form changed and the regex needs updating."
        )

    def test_every_copied_tree_is_hashed(self, copied_trees, hashed_trees):
        missing = sorted(copied_trees - hashed_trees)
        assert not missing, (
            f"Shared tree(s) {missing} are COPY'd into container images but are not "
            "passed as --extra-path to detect_pipeline_node_change.py. A change to "
            "them will NOT invalidate the source hash, so the rebuild is skipped and "
            "every container node keeps running the stale copy baked into its "
            "existing image — with no error anywhere."
        )

    def test_medialake_node_core_is_hashed(self, hashed_trees):
        """Named explicitly because this is the tree that was missing, and a
        regression here is invisible at runtime."""
        assert "medialake_node_core" in hashed_trees

    def test_node_middleware_is_hashed(self, hashed_trees):
        assert "node_middleware" in hashed_trees

    def test_the_middleware_requirements_file_is_hashed(self, images_build_commands):
        """43 Dockerfiles COPY ``layers/node-middleware-python/requirements.txt`` and
        pip-install it, so a pin bump there changes the image; without the file in
        the hash the rebuild is skipped and the old dependency set keeps running."""
        copied = set()
        for dockerfile in (REPO_ROOT / "extensions").rglob("Dockerfile*"):
            copied.update(_COPY_SHARED_FILE.findall(dockerfile.read_text(encoding="utf-8")))
        assert "requirements.txt" in copied, "guard is vacuous: no Dockerfile copies it"
        hashed = set(
            re.findall(
                r"--extra-path\s+\"?\$CODEBUILD_SRC_DIR/layers/node-middleware-python/([A-Za-z0-9_.-]+\.txt)",
                images_build_commands,
            )
        )
        assert copied <= hashed, f"copied but not hashed: {sorted(copied - hashed)}"
        for name in hashed:
            assert (SHARED_PYTHON_ROOT.parent / name).is_file(), name

    def test_the_base_image_pin_file_is_hashed_in_both_passes(self, images_build_commands):
        """The lock digests (and an internal base's resolved digest) ride in the
        hash through the per-image pin file, once per pass."""
        assert images_build_commands.count('--extra-path "$PIN_FILE"') == 2

    def test_every_hashed_tree_actually_exists(self, hashed_trees):
        """A typo'd --extra-path is as bad as a missing one: the hash silently
        contributes nothing for a path that does not resolve."""
        for tree in hashed_trees:
            assert (SHARED_PYTHON_ROOT / tree).is_dir(), (
                f"--extra-path names '{tree}', which does not exist under {SHARED_PYTHON_ROOT}"
            )

    def test_every_shared_tree_on_disk_is_hashed(self, hashed_trees):
        """The reverse direction, which is what catches a NEW shared package.

        A package added under layers/node-middleware-python/python/ is one a
        Dockerfile is about to COPY; catching it here means the hash is right
        before the first image goes stale rather than after.
        """
        on_disk = {
            path.name
            for path in SHARED_PYTHON_ROOT.iterdir()
            if path.is_dir() and not path.name.startswith((".", "__"))
        }
        assert on_disk <= hashed_trees, (
            f"Shared package(s) {sorted(on_disk - hashed_trees)} exist but are not "
            "in the container image hash."
        )


class TestZipNodesDeliberatelyDoNotHashSharedTrees:
    def test_the_zip_buildspec_passes_no_extra_path(self):
        """PYTHON zip nodes get the shared code as a LAYER, so a middleware change
        bumps the layer version rather than the node artifact. Hashing the trees
        there would rebuild and re-upload every node zip for a change that does
        not affect any of them.

        Node.js nodes are the exception, and the only one: esbuild BUNDLES the
        JS middleware source into the node's own artifact, so that one tree must
        invalidate a JS node's hash (found live: after a middleware change, the
        deployed source-media-info bundle still had the old middleware).

        The Python wheel-platform list is not a shared code tree: it decides which
        wheels a Python node with a requirements.txt bundles, so it rides in that
        node's own artifact and must invalidate its hash."""
        with ZIP_BUILDSPEC.open("r", encoding="utf-8") as fh:
            commands = _commands(yaml.safe_load(fh), "build")
        assert "detect_pipeline_node_change.py" in commands
        extra = [line for line in commands.splitlines() if "--extra-path" in line]
        assert extra, "a JS node must hash the middleware it bundles"
        assert all(
            ("nodejs*)" in line and "layers/node-middleware-js/" in line)
            or line.strip() == 'EXTRA_HASH_ARGS="--extra-path $PY_WHEEL_PLATFORMS_FILE"'
            for line in extra
        ), extra
        assert not any("node-middleware-python" in line for line in extra), extra


class TestTriggerArtifactCarriesItsDomainModules:
    """The shared pipeline-trigger zip runs on the shared_utilities layer only, so
    every ``domain.*`` / ``infra.*`` module the handler imports has to ride in the
    zip — AND be in the change hash, or an edit to it never rebuilds the artifact.

    Found live: the compound trigger imported ``domain.trigger_conditions`` from a
    zip that held only ``handler.py`` — ``ModuleNotFoundError`` on every event,
    invisible until the trigger role could write logs.
    """

    BUILDSPEC = BUILD_CONFIG / "buildspec-pipeline-trigger.yml"
    HANDLER = REPO_ROOT / "backend" / "src" / "pipelines" / "workers" / "trigger" / "handler.py"

    def _imported_modules(self) -> set[str]:
        source = self.HANDLER.read_text()
        return set(re.findall(r"from (domain\.[a-z_]+|infra\.[a-z_]+) import", source))

    def test_the_handler_imports_something_from_the_domain(self):
        assert self._imported_modules(), "guard is vacuous if the handler imports nothing"

    def test_every_imported_module_is_copied_into_the_zip(self):
        text = self.BUILDSPEC.read_text()
        for module in self._imported_modules():
            pkg, name = module.split(".")
            rel = f"backend/src/pipelines/{pkg}/{name}.py"
            assert f'cp {rel} "$BUILD_WORK_DIR/{pkg}/"' in text, (
                f"{module} is imported by the trigger handler but not copied into the zip"
            )
            assert (REPO_ROOT / rel).exists()

    def test_every_imported_module_is_in_the_change_hash(self):
        text = self.BUILDSPEC.read_text()
        for module in self._imported_modules():
            pkg, name = module.split(".")
            assert f"--extra-path backend/src/pipelines/{pkg}/{name}.py" in text, (
                f"{module} is baked into the trigger zip but not hashed — an edit would not rebuild"
            )

    def test_bundled_modules_are_self_contained(self):
        """They run with only stdlib + boto3 + shared_utilities on the path, so a
        bundled module may import the other bundled module and nothing else local."""
        text = self.BUILDSPEC.read_text()
        for module in self._imported_modules():
            pkg, name = module.split(".")
            source = (REPO_ROOT / "backend" / "src" / "pipelines" / pkg / f"{name}.py").read_text()
            for dep in re.findall(r"^from (domain\.[a-z_]+|infra\.[a-z_]+) import", source, re.M):
                assert dep in self._imported_modules() or dep.replace(".", "/") in text, (
                    f"{module} imports {dep}, which the trigger zip does not carry"
                )
