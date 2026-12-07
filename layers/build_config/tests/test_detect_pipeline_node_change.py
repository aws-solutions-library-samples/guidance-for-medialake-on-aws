"""CLI integration tests for ``detect_pipeline_node_change.py``.

Runs the CLI via ``subprocess`` against temporary directories and asserts
it prints a 12-character hash that is deterministic and changes when
files change.

"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

CLI_PATH = Path(__file__).resolve().parent.parent / "detect_pipeline_node_change.py"


def _run(source_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI_PATH), "--source-path", str(source_path)],
        capture_output=True,
        text=True,
        check=True,
    )


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_cli_prints_12_char_hash(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "handler.py", "def handler(event, ctx):\n    return {}\n")

    result = _run(src)

    assert result.returncode == 0, result.stderr
    assert len(result.stdout) == 12
    # Hex lowercase
    int(result.stdout, 16)


def test_cli_is_deterministic(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "handler.py", "x = 1\n")
    _write(src / "requirements.txt", "boto3==1.34.0\n")

    first = _run(src).stdout
    second = _run(src).stdout
    assert first == second


def test_cli_detects_edit(tmp_path: Path) -> None:
    src = tmp_path / "src"
    handler = src / "handler.py"
    _write(handler, "x = 1\n")
    before = _run(src).stdout

    handler.write_text("x = 2\n", encoding="utf-8")
    after = _run(src).stdout

    assert before != after


def test_cli_fails_for_missing_directory(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    result = subprocess.run(
        [sys.executable, str(CLI_PATH), "--source-path", str(missing)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0


def _run_with_extras(source_path: Path, *extras: Path) -> str:
    args = [sys.executable, str(CLI_PATH), "--source-path", str(source_path)]
    for extra in extras:
        args += ["--extra-path", str(extra)]
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout


def test_the_hash_moves_with_the_base_image_pin_file(tmp_path: Path) -> None:
    """A lock refresh (or a rebuilt internal base) changes only the pin file; the
    image must rebuild anyway, and must not rebuild when nothing moved."""
    src = tmp_path / "ctx"
    _write(src / "Dockerfile", "FROM public.ecr.aws/lambda/python:3.13\n")
    pins = tmp_path / "pins" / "base-image-pins.txt"
    reqs = tmp_path / "mw" / "requirements.txt"
    _write(
        pins,
        "public.ecr.aws/lambda/python:3.13 public.ecr.aws/lambda/python@sha256:" + "1" * 64 + "\n",
    )
    _write(reqs, "pydantic==2.12.0\n")

    before = _run_with_extras(src, reqs, pins)
    assert _run_with_extras(src, reqs, pins) == before

    pins.write_text(pins.read_text().replace("1" * 64, "2" * 64), encoding="utf-8")
    after_pin = _run_with_extras(src, reqs, pins)
    assert after_pin != before

    pins.write_text(pins.read_text() + "internal-base 1.dkr.ecr/x@sha256:" + "3" * 64 + "\n")
    assert _run_with_extras(src, reqs, pins) != after_pin


def test_the_hash_moves_with_the_middleware_requirements_file(tmp_path: Path) -> None:
    src = tmp_path / "ctx"
    _write(src / "Dockerfile", "FROM scratch\n")
    pins = tmp_path / "pins" / "base-image-pins.txt"
    reqs = tmp_path / "mw" / "requirements.txt"
    _write(pins, "")
    _write(reqs, "pydantic==2.12.0\n")

    before = _run_with_extras(src, reqs, pins)
    reqs.write_text("pydantic==2.12.1\n", encoding="utf-8")
    assert _run_with_extras(src, reqs, pins) != before


def test_the_pin_file_is_namespaced_by_name_not_location(tmp_path: Path) -> None:
    """The buildspec writes each image's pin file to its own /tmp directory; the
    hash must not depend on that directory, or every build would rebuild."""
    src = tmp_path / "ctx"
    _write(src / "Dockerfile", "FROM scratch\n")
    a = _write_and_return(tmp_path / "a" / "base-image-pins.txt", "x\n")
    b = _write_and_return(tmp_path / "b" / "base-image-pins.txt", "x\n")
    assert _run_with_extras(src, a) == _run_with_extras(src, b)


def _write_and_return(path: Path, content: str) -> Path:
    _write(path, content)
    return path
