"""The base-image digest lock: parsing, pins, the pin file, docker calls and ``check``.

``base_image_lock.py`` decides which digest every external ``FROM`` under
``extensions/`` is built on. A parse that misses a ``FROM`` leaves that base on a
moving tag; a parse that reads ``from PIL import …`` inside a ``RUN`` as an
instruction fails a build for nothing. ``materialize`` and ``verify-built-on`` are
tested against a stub docker that records its argv, because no Docker daemon runs
here.

"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import base_image_lock as bil
import pytest

BUILD_CONFIG = Path(__file__).resolve().parent.parent
REPO_ROOT = BUILD_CONFIG.parent.parent
CLI = BUILD_CONFIG / "base_image_lock.py"

D1 = "sha256:" + "1" * 64
D2 = "sha256:" + "2" * 64
LAMBDA = "public.ecr.aws/lambda/python:3.13"
SLIM = "public.ecr.aws/docker/library/python:3.13-slim"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _lock_file(path: Path, images: dict[str, str]) -> Path:
    doc = {"images": {k: {"digest": v, "resolved_at": "2026-11-20"} for k, v in images.items()}}
    return _write(path, json.dumps(doc))


class TestParseFromRefs:
    def test_platform_flag_and_stage_alias_are_stripped(self) -> None:
        lines = bil.parse_from_refs(f"FROM --platform=linux/arm64 {SLIM} AS runtime\n")
        assert [(f.ref, f.kind, f.alias) for f in lines] == [(SLIM, "external", "runtime")]

    def test_kinds(self) -> None:
        text = "\n".join(
            [
                "ARG BASE_IMAGE",
                f"FROM {LAMBDA} AS wheelbuilder",
                "FROM ${BASE_IMAGE}",
                "FROM $OTHER",
                "FROM wheelbuilder AS again",
                "FROM scratch",
                f"FROM {SLIM.split(':')[0]}@{D1}",
            ]
        )
        assert [f.kind for f in bil.parse_from_refs(text)] == [
            "external",
            "arg",
            "arg",
            "stage",
            "scratch",
            "digest",
        ]

    def test_from_is_case_insensitive(self) -> None:
        assert [f.ref for f in bil.parse_from_refs(f"from {LAMBDA}\n")] == [LAMBDA]

    def test_python_from_inside_a_continued_run_is_not_an_instruction(self) -> None:
        text = (
            f"FROM {LAMBDA}\n"
            'RUN python -c "import onnxruntime; \\\n'
            "    from PIL import Image, features; \\\n"
            "\n"
            "    # a comment inside the continuation\n"
            '    from llama_cpp import Llama"\n'
        )
        assert [f.ref for f in bil.parse_from_refs(text)] == [LAMBDA]

    def test_heredoc_bodies_are_skipped(self) -> None:
        text = f"FROM {LAMBDA}\nRUN <<EOF\nfrom PIL import Image\nEOF\nFROM {SLIM}\n"
        assert [f.ref for f in bil.parse_from_refs(text)] == [LAMBDA, SLIM]

    def test_comments_are_skipped(self) -> None:
        assert bil.parse_from_refs(f"# FROM {SLIM}\nFROM {LAMBDA}\n")[0].ref == LAMBDA


class TestRepoOf:
    @pytest.mark.parametrize(
        ("ref", "repo"),
        [
            (LAMBDA, "public.ecr.aws/lambda/python"),
            ("localhost:5000/x/y:1", "localhost:5000/x/y"),
            ("localhost:5000/x/y", "localhost:5000/x/y"),
            (f"public.ecr.aws/a/b@{D1}", "public.ecr.aws/a/b"),
            (
                "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu",
                "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference",
            ),
        ],
    )
    def test_the_tag_is_split_off(self, ref: str, repo: str) -> None:
        assert bil.repo_of(ref) == repo


class TestPins:
    def test_pins_are_sorted_unique_and_digest_pinned(self, tmp_path: Path) -> None:
        df = _write(
            tmp_path / "Dockerfile",
            f"FROM {SLIM} AS a\nFROM {LAMBDA} AS b\nFROM {SLIM}\nFROM ${{BASE_IMAGE}}\n",
        )
        pins = bil.pins_for(df, {LAMBDA: D1, SLIM: D2})
        assert pins == [
            (SLIM, f"public.ecr.aws/docker/library/python@{D2}"),
            (LAMBDA, f"public.ecr.aws/lambda/python@{D1}"),
        ]

    def test_a_ref_missing_from_the_lock_is_an_error(self, tmp_path: Path) -> None:
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA}\n")
        with pytest.raises(bil.LockError, match=r"not in base-images\.lock\.json"):
            bil.pins_for(df, {})

    def test_final_ref_follows_stage_aliases(self, tmp_path: Path) -> None:
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA} AS base\nFROM base\n")
        assert bil.final_ref(df) == LAMBDA

    def test_final_ref_is_empty_for_a_build_arg_base(self, tmp_path: Path) -> None:
        df = _write(
            tmp_path / "Dockerfile", f"FROM {LAMBDA} AS b\nARG BASE_IMAGE\nFROM ${{BASE_IMAGE}}\n"
        )
        assert bil.final_ref(df) == ""


class TestPinFile:
    def test_content_lists_each_pin(self, tmp_path: Path) -> None:
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA}\n")
        assert bil.pin_file_text(df, lock={LAMBDA: D1}) == (
            f"{LAMBDA} public.ecr.aws/lambda/python@{D1}\n"
        )

    def test_internal_base_line(self, tmp_path: Path) -> None:
        df = _write(tmp_path / "Dockerfile", "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n")
        uri = f"1.dkr.ecr.us-east-1.amazonaws.com/nodes@{D2}"
        assert bil.pin_file_text(df, uri, lock={}) == f"internal-base {uri}\n"

    def test_the_cli_writes_the_file(self, tmp_path: Path) -> None:
        # Real lock, real Dockerfile shape: the CLI must work from the buildspec.
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA}\n")
        out = tmp_path / "pins" / bil.PIN_FILE_NAME
        subprocess.run(
            [
                sys.executable,
                str(CLI),
                "write-pin-file",
                str(df),
                str(out),
                "--internal-base",
                "x@y",
            ],
            check=True,
            capture_output=True,
        )
        lines = out.read_text().splitlines()
        assert lines[0].startswith(f"{LAMBDA} public.ecr.aws/lambda/python@sha256:")
        assert lines[1] == "internal-base x@y"


@pytest.fixture
def stub_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A docker CLI that logs argv and answers ``image inspect`` from files."""
    log = tmp_path / "docker.log"
    layers_dir = tmp_path / "layers"
    layers_dir.mkdir()
    script = tmp_path / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'if [ "$1" = image ] && [ "$2" = inspect ]; then\n'
        "  for last; do :; done\n"
        f'  f="{layers_dir}/$(echo "$last" | tr "/:@" "___")"\n'
        '  [ -f "$f" ] && cat "$f" && exit 0\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("DOCKER_BIN", str(script))

    def set_layers(image: str, layers: list[str]) -> None:
        name = image.replace("/", "_").replace(":", "_").replace("@", "_")
        (layers_dir / name).write_text(json.dumps(layers))

    def calls() -> list[str]:
        return log.read_text().splitlines() if log.exists() else []

    return set_layers, calls


class TestDocker:
    def test_materialize_pulls_the_digest_and_tags_the_ref(
        self, tmp_path: Path, stub_docker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, calls = stub_docker
        monkeypatch.setattr(bil, "LOCK_PATH", _lock_file(tmp_path / "lock.json", {LAMBDA: D1}))
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA}\n")
        bil.materialize(df, "linux/arm64")
        pinned = f"public.ecr.aws/lambda/python@{D1}"
        assert calls() == [f"pull --platform linux/arm64 {pinned}", f"tag {pinned} {LAMBDA}"]

    def test_verify_passes_when_the_base_layers_are_a_prefix(
        self, tmp_path: Path, stub_docker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_layers, _ = stub_docker
        monkeypatch.setattr(bil, "LOCK_PATH", _lock_file(tmp_path / "lock.json", {LAMBDA: D1}))
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA}\nRUN true\n")
        pinned = f"public.ecr.aws/lambda/python@{D1}"
        set_layers(pinned, ["sha256:a", "sha256:b"])
        set_layers("repo:built", ["sha256:a", "sha256:b", "sha256:c"])
        assert bil.verify_built_on(df, "repo:built") == pinned

    def test_verify_fails_when_the_build_used_another_base(
        self, tmp_path: Path, stub_docker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_layers, _ = stub_docker
        monkeypatch.setattr(bil, "LOCK_PATH", _lock_file(tmp_path / "lock.json", {LAMBDA: D1}))
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA}\n")
        set_layers(f"public.ecr.aws/lambda/python@{D1}", ["sha256:a", "sha256:b"])
        set_layers("repo:built", ["sha256:z", "sha256:b", "sha256:c"])
        with pytest.raises(bil.LockError, match="not built on"):
            bil.verify_built_on(df, "repo:built")

    def test_verify_skips_a_build_arg_base_without_calling_docker(
        self, tmp_path: Path, stub_docker
    ) -> None:
        _, calls = stub_docker
        df = _write(tmp_path / "Dockerfile", "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n")
        assert bil.verify_built_on(df, "repo:built") == ""
        assert calls() == []

    def test_a_failing_docker_fails_the_cli(self, tmp_path: Path) -> None:
        df = _write(tmp_path / "Dockerfile", f"FROM {LAMBDA}\n")
        env = {**os.environ, "DOCKER_BIN": "false"}
        done = subprocess.run(
            [sys.executable, str(CLI), "materialize", str(df), "--platform", "linux/arm64"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert done.returncode == 1
        assert "exited" in done.stderr


class TestCheck:
    def _tree(self, root: Path, images: dict[str, str]) -> Path:
        _write(root / "extensions" / "nodes" / "n" / "1.0.0" / "Dockerfile", f"FROM {LAMBDA}\n")
        _write(
            root / "extensions" / "images" / "i" / "1.0.0" / "Dockerfile",
            f"FROM --platform=linux/arm64 {SLIM}\nFROM ${{BASE_IMAGE}}\n",
        )
        return _lock_file(root / "layers" / "build_config" / bil.LOCK_FILE_NAME, images)

    def test_a_complete_lock_passes(self, tmp_path: Path) -> None:
        self._tree(tmp_path, {LAMBDA: D1, SLIM: D2})
        assert bil.check(tmp_path) == []
        assert bil.refs(tmp_path) == [SLIM, LAMBDA]

    def test_a_missing_ref_is_reported_against_the_dockerfile(self, tmp_path: Path) -> None:
        self._tree(tmp_path, {LAMBDA: D1})
        problems = bil.check(tmp_path)
        assert len(problems) == 1
        path, message = problems[0]
        assert path.parts[-4:] == ("images", "i", "1.0.0", "Dockerfile")
        assert SLIM in message

    def test_a_bad_digest_is_reported(self, tmp_path: Path) -> None:
        self._tree(tmp_path, {LAMBDA: "sha256:abc", SLIM: D2})
        [(path, message)] = bil.check(tmp_path)
        assert path.name == bil.LOCK_FILE_NAME
        assert "64 lowercase hex" in message

    def test_an_unused_entry_is_reported(self, tmp_path: Path) -> None:
        self._tree(tmp_path, {LAMBDA: D1, SLIM: D2, "public.ecr.aws/x/y:1": D1})
        [(path, message)] = bil.check(tmp_path)
        assert path.name == bil.LOCK_FILE_NAME
        assert "public.ecr.aws/x/y:1" in message and "no Dockerfile" in message

    def test_the_real_tree_passes(self) -> None:
        assert bil.check(REPO_ROOT) == []

    def test_the_real_lock_pins_every_ref_by_sha256(self) -> None:
        lock = bil.load_lock()
        assert set(lock) == set(bil.refs(REPO_ROOT))
        assert len(lock) >= 1

    def test_the_cli_exits_non_zero_on_a_problem(self, tmp_path: Path) -> None:
        self._tree(tmp_path, {LAMBDA: D1})
        done = subprocess.run(
            [sys.executable, str(CLI), "check", "--repo-root", str(tmp_path)],
            capture_output=True,
            text=True,
        )
        assert done.returncode == 1
        assert SLIM in done.stderr
