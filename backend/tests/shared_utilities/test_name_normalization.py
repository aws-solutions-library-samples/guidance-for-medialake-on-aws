"""The initials rule is one rule in three implementations.

Python (identity resolution), Java (the OpenSearch char filter, run here with the local JDK
when one is available) and TypeScript (the frontend; its own test reads the same table).
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

from shared_utilities.name_normalization import INITIALS_PATTERN_JAVA, normalize_initials

CASES = json.loads(
    (pathlib.Path(__file__).resolve().parent / "initials_normalization_cases.json").read_text(
        encoding="utf-8"
    )
)["cases"]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_python(text, expected):
    assert normalize_initials(text) == expected


def test_the_assets_baseline_carries_the_same_pattern():
    import json

    path = (
        pathlib.Path(__file__).resolve().parents[3]
        / "contracts"
        / "indexes"
        / "assets.baseline.json"
    )
    kinds = json.loads(path.read_text(encoding="utf-8"))["kinds"]
    for kind in ("asset", "segment"):
        analysis = kinds[kind]["settings"]["analysis"]
        assert analysis["char_filter"]["initials"]["pattern"] == INITIALS_PATTERN_JAVA
        assert analysis["analyzer"]["default"]["char_filter"] == ["initials"]


def _has_jdk() -> bool:
    """A runnable ``java``. macOS ships a /usr/bin/java stub that exits 1 with no JDK."""
    if shutil.which("java") is None:
        return False
    probe = subprocess.run(["java", "-version"], capture_output=True, timeout=30)
    return probe.returncode == 0


@pytest.mark.skipif(not _has_jdk(), reason="no JDK to run the Java pattern")
def test_java(tmp_path):
    (tmp_path / "p.txt").write_text(INITIALS_PATTERN_JAVA, encoding="utf-8")
    (tmp_path / "in.txt").write_text("\n".join(t for t, _ in CASES) + "\n", encoding="utf-8")
    (tmp_path / "C.java").write_text(
        "import java.nio.file.*;public class C{public static void main(String[] a)throws "
        'Exception{String p=Files.readString(Path.of("p.txt"));for(String l:'
        'Files.readAllLines(Path.of("in.txt")))System.out.println(l.replaceAll(p,""));}}',
        encoding="utf-8",
    )
    out = subprocess.run(
        ["java", "C.java"], cwd=tmp_path, capture_output=True, text=True, check=True, timeout=120
    ).stdout.split("\n")
    assert out[: len(CASES)] == [expected for _, expected in CASES]
