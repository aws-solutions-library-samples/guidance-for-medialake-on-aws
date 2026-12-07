"""A CodeBuild build that failed must not publish, and an install must not fail quietly.

**Why this file exists.** CodeBuild reports a failure two ways it is easy to miss:

- A multi-line command is one shell script, and only its LAST statement's exit status
  counts unless the script sets ``-e``. A ``pip install`` inside an ``if`` body followed by
  an ``echo`` "succeeded" when pip failed: domain-nodes v20 shipped at 73 KB instead of
  8.9 MB and the Nodes service could not import (<dev-account>, 2026-11-08).
- ``post_build`` runs even when ``build`` failed (probed in a dev account, 2026-11-10:
  ``BUILD:FAILED`` then ``POST_BUILD:SUCCEEDED``). A ``post_build`` that publishes a layer
  version or rewrites an SSM pointer then publishes whatever the failed build left.

**What this asserts.**

- Every buildspec whose ``post_build`` publishes starts it with the
  ``CODEBUILD_BUILD_SUCCEEDING`` refusal, YAML files and the inline ones alike.
- No multi-line command installs packages without ``set -e``, unless the install is the
  test of an ``if`` or is followed only by statements that exit on failure.
- An install whose failure is explicitly ignored (``|| true``) is a recorded decision in
  :data:`_IGNORED_INSTALLS`, not a default.
- The inline layer buildspec retries pip, exits when it never succeeds, and checks every
  requirement landed before anything strips ``*.dist-info``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from constructs.compute.buildspec_guards import REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD
from repo_paths import REPO_ROOT

_BUILDSPEC_DIRS = (REPO_ROOT / "layers" / "buildspecs", REPO_ROOT / "layers" / "build_config")

#: Commands that publish something another stack or service reads.
_PUBLISHES = re.compile(
    r"publish-layer-version|ssm put-parameter|aws s3 (cp|sync)|put-item|docker push"
)

#: Statements that install packages or toolchains.
_INSTALLS = re.compile(
    r"\b(pip3? install|python3? -m pip install|uv pip install|npm (ci|install)|pnpm (i|install)"
    r"|apt-get install|yum install|dnf install)\b"
    # A toolchain downloaded and unpacked or run in one pipe (rustup, a Go tarball).
    r"|\bcurl\b[^|]*\|\s*(sh|bash|tar)\b"
)

#: Installs whose failure is ignored on purpose: ``file name: reason``.
_IGNORED_INSTALLS = {
    "buildspec-intent-router-gguf.yml": (
        "llama.cpp's requirements.txt only adds optional converter extras; "
        "convert_hf_to_gguf.py imports gguf from the checkout's own gguf-py, and the "
        "build fails at conversion if anything it needs is missing"
    ),
}

#: ``layers/buildspecs/build-layer.yml`` is not referenced by any CodeBuild project:
#: the shared layer projects use the inline buildspec in ``layer_build_project.py``.
_UNUSED = {"build-layer.yml"}


def _buildspecs() -> list[Path]:
    return sorted(
        p
        for d in _BUILDSPEC_DIRS
        for p in d.glob("*.yml")
        if "phases" in (yaml.safe_load(p.read_text()) or {}) and p.name not in _UNUSED
    )


def _commands(phase: dict | None) -> list[str]:
    return [c for c in (phase or {}).get("commands") or [] if isinstance(c, str)]


def _statements(command: str) -> list[str]:
    return [
        line.strip()
        for line in command.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


@pytest.mark.parametrize("path", _buildspecs(), ids=lambda p: p.name)
def test_a_failed_build_publishes_nothing(path: Path) -> None:
    post = _commands(yaml.safe_load(path.read_text())["phases"].get("post_build"))
    if not any(_PUBLISHES.search(c) for c in post):
        return
    first = " ".join(_statements(post[0]))
    assert 'CODEBUILD_BUILD_SUCCEEDING" != "1"' in first and "exit 1" in first, (
        f"{path.name}: post_build publishes but does not first refuse after a failed build"
    )


@pytest.mark.parametrize("path", _buildspecs(), ids=lambda p: p.name)
def test_no_install_fails_quietly(path: Path) -> None:
    spec = yaml.safe_load(path.read_text())
    problems: list[str] = []
    for name, phase in spec["phases"].items():
        for command in _commands(phase):
            lines = _statements(command)
            sets_e = any(re.match(r"set -[a-z]*e", s) for s in lines)
            for i, s in enumerate(lines):
                if s.startswith(("echo ", "printf ")) or not _INSTALLS.search(s):
                    continue
                if re.search(r"\|\|\s*(true|:)\b", s):
                    if path.name not in _IGNORED_INSTALLS:
                        problems.append(f"{name}: failure ignored: {s[:100]}")
                    continue
                if len(lines) == 1 or sets_e:
                    continue
                if re.match(r"(if|elif|while|until)\b", s) or re.search(r"\|\|\s*(\{|exit)", s):
                    continue
                problems.append(f"{name}: unguarded in a multi-line command: {s[:100]}")
    assert not problems, f"{path.name}:\n  " + "\n  ".join(problems)


def test_the_inline_layer_buildspec_retries_pip_and_checks_what_landed() -> None:
    from constructs.compute.layer_build_project import _get_layer_buildspec

    phases = _get_layer_buildspec()["phases"]
    build = phases["build"]["commands"]
    install = next(i for i, c in enumerate(build) if "pip install" in c)
    verify = next(i for i, c in enumerate(build) if "MISSING:" in c)
    strip = next(i for i, c in enumerate(build) if "*.dist-info" in c and "rm -rf" in c)
    assert "for attempt in 1 2 3" in build[install] and "exit 1" in build[install]
    assert install < verify < strip, "requirements must be checked before dist-info is stripped"
    assert phases["post_build"]["commands"][0] == REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD


def test_the_connector_buildspec_refuses_to_publish_after_a_failed_build() -> None:
    import inspect

    from constructs.domain import connector_build_project

    source = inspect.getsource(connector_build_project)
    post = source[source.index('"post_build"') :]
    assert post.index("REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD") < post.index("aws s3 cp")
