"""Static YAML sanity test for ``buildspec-pipeline-nodes.yml``.

Loads the file with ``yaml.safe_load`` and asserts the required phases
and runtimes are declared. Catches YAML syntax errors without needing
CodeBuild to run.

"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

BUILDSPEC = Path(__file__).resolve().parent.parent / "buildspec-pipeline-nodes.yml"


@pytest.fixture(scope="module")
def spec() -> dict:
    with BUILDSPEC.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _flatten_commands(commands: list) -> str:
    """Join CodeBuild commands into a single searchable string.

    YAML literal ``|`` blocks are loaded as strings already, but any other
    non-string entries (dicts, lists) are repr'd so ``in`` still works.
    """
    parts: list[str] = []
    for cmd in commands or []:
        if isinstance(cmd, str):
            parts.append(cmd)
        else:
            parts.append(repr(cmd))
    return "\n".join(parts)


def test_buildspec_version(spec: dict) -> None:
    assert spec.get("version") == 0.2


def test_required_phases_present(spec: dict) -> None:
    phases = spec.get("phases") or {}
    for name in ("install", "pre_build", "build", "post_build"):
        assert name in phases, f"Missing required phase: {name}"


def test_install_phase_has_python_and_nodejs_runtimes(spec: dict) -> None:
    runtimes = spec["phases"]["install"].get("runtime-versions") or {}
    assert runtimes.get("python") == 3.13
    # 24, per .nvmrc and AGENTS.md. The buildspec was bumped and this assertion was not,
    # which nothing noticed because no CI job runs this suite (see the Makefile target
    # added alongside this change).
    assert runtimes.get("nodejs") == 24


def test_install_phase_enables_pnpm(spec: dict) -> None:
    joined = _flatten_commands(spec["phases"]["install"].get("commands"))
    assert "corepack enable" in joined
    assert "pnpm" in joined


def test_pre_build_checks_manifest_exists(spec: dict) -> None:
    joined = _flatten_commands(spec["phases"]["pre_build"].get("commands"))
    assert "node_registry.py --emit" in joined  # derived, not a checked-in file


def test_build_phase_runs_detect_cli(spec: dict) -> None:
    joined = _flatten_commands(spec["phases"]["build"].get("commands"))
    assert "detect_pipeline_node_change.py" in joined


def test_build_phase_uploads_to_pipeline_nodes_prefix(spec: dict) -> None:
    joined = _flatten_commands(spec["phases"]["build"].get("commands"))
    # Content-addressed S3 key shape.
    assert "pipeline-nodes/$NODE_ID/$VERSION/$SHA12/handler.zip" in joined


def test_build_phase_writes_five_ssm_params(spec: dict) -> None:
    joined = _flatten_commands(spec["phases"]["build"].get("commands"))
    for suffix in (
        "artifact-s3-key",
        "artifact-hash",
        "built-at",
        "runtime",
        "source-hash",
    ):
        assert suffix in joined, f"Missing SSM parameter write: {suffix}"


def test_the_presence_check_distinguishes_a_403_from_a_404(spec: dict) -> None:
    """A head-object failure that is not a 404 must be reported, not read as "missing".

    The build role was missing ``s3:GetObject``, so ``head-object`` answered 403; the check
    discarded stderr and treated every failure as an absent artifact. Result: all ~100
    nodes rebuilt on every deploy behind the perfectly plausible line "Source unchanged but
    artifact MISSING ... — rebuilding", the skip path never executed once, and it stayed
    merely wasteful until the total crossed the deploy trigger's 15-minute Lambda ceiling
    and became "Timed out waiting for build ...".

    So the buildspec must capture the error and say when it cannot answer the question.
    """
    build = _flatten_commands(spec["phases"]["build"]["commands"])
    assert "head-object" in build
    # stderr captured into a variable rather than sent to /dev/null.
    assert "HEAD_ERR=" in build
    assert "2>&1 >/dev/null" in build
    # And a 404 is told apart from everything else.
    assert "404" in build


def test_the_presence_check_names_the_likely_cause(spec: dict) -> None:
    # The diagnosis cost hours the first time. The build should hand it to the next
    # reader rather than making them re-derive it from a rebuild count.
    build = _flatten_commands(spec["phases"]["build"]["commands"])
    assert "s3:GetObject" in build


def test_a_nodejs_node_hash_includes_the_js_middleware_it_bundles(spec: dict) -> None:
    """A JS node bundles layers/node-middleware-js into its artifact, so a
    middleware change must rebuild it — hashing src/ alone never did."""
    script = _flatten_commands(spec["phases"]["build"].get("commands"))
    assert "nodejs*)" in script
    assert (
        "--extra-path $CODEBUILD_SRC_DIR/layers/node-middleware-js/nodejs/node_middleware" in script
    )
    assert '--source-path "$SOURCE_PATH" $EXTRA_HASH_ARGS' in script


PLATFORMS_FILE = BUILDSPEC.parent / "python-node-wheel-platforms.txt"


def _platform_baselines() -> list[str]:
    lines = PLATFORMS_FILE.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_python_wheels_cover_the_glibc_baselines_pinned_wheels_ship_for() -> None:
    """Pillow 12+ publishes only manylinux_2_28 aarch64 wheels. With manylinux2014 as the only
    --platform, pip found none, fell back to the host install and shipped x86 Pillow and numpy:
    every content-routing-evidence frame then failed with ImportError on the arm64 function."""
    baselines = _platform_baselines()
    assert "manylinux2014" in baselines
    assert "manylinux_2_28" in baselines
    # The Lambda python3.13 runtime is Amazon Linux 2023 (glibc 2.34); nothing newer loads.
    assert all(b == "manylinux2014" or int(b.split("_")[2]) <= 34 for b in baselines)


def test_python_install_passes_every_baseline_for_the_node_architecture(spec: dict) -> None:
    script = _flatten_commands(spec["phases"]["build"]["commands"])
    assert "--platform manylinux2014_aarch64" not in script
    assert "grep -v '^\\s*#' \"$PY_WHEEL_PLATFORMS_FILE\"" in script
    assert 'PLATFORM_ARGS="$PLATFORM_ARGS --platform ${BASELINE}_${WHEEL_ARCH}"' in script
    assert 'arm64) WHEEL_ARCH="aarch64"; FOREIGN_ARCH="x86_64" ;;' in script


def test_python_build_refuses_native_modules_for_the_wrong_architecture(spec: dict) -> None:
    script = _flatten_commands(spec["phases"]["build"]["commands"])
    assert 'find "$BUILD_WORK_DIR" -name "*-${FOREIGN_ARCH}-linux-gnu.so"' in script
    guard = script[script.index("FOREIGN_SO=$(find") :]
    assert 'if [ -n "$FOREIGN_SO" ]; then' in guard
    assert "exit 1" in guard[: guard.index("\n        fi")]


def test_a_python_node_with_requirements_hashes_the_platform_list(spec: dict) -> None:
    """A fix to the platform list must rebuild the nodes built with the wrong wheels."""
    script = _flatten_commands(spec["phases"]["build"]["commands"])
    assert (
        'if [ "$BUILD_STRATEGY" = "python" ] && [ -f "$SOURCE_PATH/requirements.txt" ]; then'
        in script
    )
    assert 'EXTRA_HASH_ARGS="--extra-path $PY_WHEEL_PLATFORMS_FILE"' in script
    assert script.index("PY_WHEEL_PLATFORMS_FILE=") < script.index("detect_pipeline_node_change.py")
