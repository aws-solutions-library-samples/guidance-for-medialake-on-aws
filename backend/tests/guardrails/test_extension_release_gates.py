"""Guardrails for deterministic extension release-history gates G2 and G3."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = str(REPO_ROOT / "scripts")
if SCRIPTS not in sys.path:
    # Appended, not prepended: nothing in scripts/ may shadow a real import.
    sys.path.append(SCRIPTS)

from extlint import common  # noqa: E402
from extlint import gates_release as release_gates  # noqa: E402
from extlint.discovery import Artifact, Version  # noqa: E402

common.ensure_shared_utilities_on_path()
from shared_utilities.release import parse_release_record  # noqa: E402


def _record(
    released_at: date,
    *,
    supersedes: str | None = None,
    date_source: str = "authored",
):
    return parse_release_record(
        {
            "api_version": "medialake.release/v1",
            "released_at": released_at,
            "date_source": date_source,
            "change_kind": "fix",
            "supersedes": supersedes,
            "notes": "guardrail fixture",
        }
    )


def _context(
    *records: tuple[str, date, str | None, str],
    artifact_path: str = "nodes/example",
    today: date = date(2026, 10, 18),
) -> release_gates.Context:
    root = Path("extensions") / artifact_path
    versions = tuple(
        Version("node", root.name, version, root / version)
        for version, _released_at, _supersedes, _date_source in records
    )
    artifact = Artifact("node", root.name, root, versions)
    parsed = {
        version.dir: _record(released_at, supersedes=supersedes, date_source=date_source)
        for version, (_name, released_at, supersedes, date_source) in zip(
            versions, records, strict=True
        )
    }
    return release_gates.Context(
        extensions_root=Path("extensions"),
        artifacts=[artifact],
        records=parsed,
        today=today,
    )


def _messages(result: common.GateResult) -> list[str]:
    return [finding.message for finding in result.findings]


def test_g2_rejects_unexempted_date_inversion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release_gates, "G2_EXEMPTIONS", {})
    ctx = _context(
        ("1.0.0", date(2026, 6, 2), None, "authored"),
        ("1.1.0", date(2026, 6, 1), "1.0.0", "authored"),
    )

    assert any(
        "cannot be released earlier" in message
        for message in _messages(release_gates.gate_g2_monotonic(ctx))
    )


def test_g2_rejects_unexempted_nonadjacent_supersedes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(release_gates, "G2_EXEMPTIONS", {})
    ctx = _context(
        ("1.0.0", date(2026, 6, 1), None, "authored"),
        ("1.0.1", date(2026, 6, 2), "1.0.0", "authored"),
        ("1.1.0", date(2026, 6, 3), "1.0.0", "authored"),
    )

    assert any(
        "supersedes 1.0.0 but the previous version directory is 1.0.1" in message
        for message in _messages(release_gates.gate_g2_monotonic(ctx))
    )


def test_g2_exemption_suppresses_only_its_named_predicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = ("nodes/example", "1.0.0", "1.1.0", "released_at")
    monkeypatch.setattr(
        release_gates,
        "G2_EXEMPTIONS",
        {key: "The minor and patch histories were authored on parallel branches."},
    )
    ctx = _context(
        ("1.0.0", date(2026, 6, 2), None, "authored"),
        ("1.1.0", date(2026, 6, 1), "0.9.0", "authored"),
    )

    messages = _messages(release_gates.gate_g2_monotonic(ctx))
    assert not any("cannot be released earlier" in message for message in messages)
    assert any("supersedes 0.9.0" in message for message in messages)


@pytest.mark.parametrize(
    ("records", "exemptions", "expected"),
    [
        (
            (("1.0.0", date(2026, 6, 1), None, "authored"),),
            {("nodes/missing", "1.0.0", "1.1.0", "released_at"): "Historical branch union."},
            "missing artifact",
        ),
        (
            (
                ("1.0.0", date(2026, 6, 1), None, "authored"),
                ("1.1.0", date(2026, 6, 2), "1.0.0", "authored"),
            ),
            {("nodes/example", "1.0.0", "1.1.0", "released_at"): "Historical branch union."},
            "nonviolating",
        ),
        (
            (
                ("1.0.0", date(2026, 6, 1), None, "authored"),
                ("1.0.1", date(2026, 6, 2), "1.0.0", "authored"),
                ("1.1.0", date(2026, 6, 3), "1.0.0", "authored"),
            ),
            {("nodes/example", "1.0.0", "1.1.0", "supersedes"): "Historical branch union."},
            "stale",
        ),
        (
            (
                ("1.0.0", date(2026, 6, 2), None, "authored"),
                ("1.1.0", date(2026, 6, 1), "1.0.0", "authored"),
            ),
            {("nodes/example", "1.0.0", "1.1.0", "released_at"): ""},
            "has no reason",
        ),
    ],
)
def test_g2_exemption_ceiling_must_remain_reasoned_and_live(
    monkeypatch: pytest.MonkeyPatch,
    records: tuple[tuple[str, date, str | None, str], ...],
    exemptions: dict[release_gates.G2ExemptionKey, str],
    expected: str,
) -> None:
    monkeypatch.setattr(release_gates, "G2_EXEMPTIONS", exemptions)

    assert any(
        expected in message
        for message in _messages(release_gates.gate_g2_monotonic(_context(*records)))
    )


def test_shipped_g2_exemption_ceiling_is_exact_reasoned_and_clean() -> None:
    # Every extension is a single 1.0.0 version, so no branch-union history needs an exemption.
    assert len(release_gates.G2_EXEMPTIONS) == 0
    assert all(reason.strip() for reason in release_gates.G2_EXEMPTIONS.values())

    ctx = release_gates.Context.build(common.EXTENSIONS)
    g1 = release_gates.gate_g1_structure(ctx)
    assert g1.ok, [str(finding) for finding in g1.findings]
    g2 = release_gates.gate_g2_monotonic(ctx)
    assert g2.ok, [str(finding) for finding in g2.findings]


def test_g3_inception_floor_does_not_depend_on_git_history() -> None:
    assert date(2026, 5, 4) == common.REPOSITORY_INCEPTION
    ctx = _context(("1.0.0", date(2026, 5, 3), None, "authored"))

    assert any(
        "predates the repo's first commit (2026-05-04)" in message
        for message in _messages(release_gates.gate_g3_plausible(ctx))
    )


def test_g3_rejects_future_release_dates() -> None:
    ctx = _context(
        ("1.0.0", date(2026, 10, 19), None, "authored"),
        today=date(2026, 10, 18),
    )

    assert any(
        "is in the future" in message for message in _messages(release_gates.gate_g3_plausible(ctx))
    )


def test_g3_rejects_post_contract_git_backfill() -> None:
    ctx = _context(("1.0.0", date(2026, 9, 19), None, "git-backfill"))

    assert any(
        "after the contract landed (2026-09-18)" in message
        for message in _messages(release_gates.gate_g3_plausible(ctx))
    )


@pytest.fixture()
def repo_tmp(tmp_path: Path):
    """A scratch dir INSIDE the repo: gate findings are reported repo-relative."""
    import shutil
    import uuid

    scratch = common.REPO_ROOT / ".pytest-extlint" / uuid.uuid4().hex
    scratch.mkdir(parents=True)
    try:
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        try:
            scratch.parent.rmdir()
        except OSError:
            pass


def _node_context(tmp_path: Path, manifest: dict) -> release_gates.Context:
    import json as _json

    root = tmp_path / "nodes" / "example"
    vdir = root / "1.0.0"
    vdir.mkdir(parents=True)
    (vdir / "node-manifest.json").write_text(_json.dumps(manifest), encoding="utf-8")
    version = Version("node", root.name, "1.0.0", vdir)
    return release_gates.Context(
        extensions_root=tmp_path,
        artifacts=[Artifact("node", root.name, root, (version,))],
        records={},
        today=date(2026, 10, 29),
    )


@pytest.mark.parametrize("runtime", ["nodejs24.x", "java21", "provided.al2023"])
def test_g18_refuses_map_compatible_outside_python(repo_tmp: Path, runtime: str) -> None:
    from extlint.gates_map import gate_g18_map_runtime

    result = gate_g18_map_runtime(
        _node_context(repo_tmp, {"runtime": runtime, "map_compatible": True})
    )
    assert len(result.findings) == 1
    assert runtime in _messages(result)[0]


def test_g18_allows_python_and_non_declaring_nodes(repo_tmp: Path) -> None:
    from extlint.gates_map import gate_g18_map_runtime

    assert not gate_g18_map_runtime(
        _node_context(repo_tmp / "py", {"runtime": "python3.13", "map_compatible": True})
    ).findings
    assert not gate_g18_map_runtime(
        _node_context(repo_tmp / "js", {"runtime": "nodejs24.x", "map_compatible": False})
    ).findings


def test_g18_is_clean_on_the_shipped_tree() -> None:
    from extlint.gates_map import gate_g18_map_runtime

    result = gate_g18_map_runtime(release_gates.Context.build(common.EXTENSIONS))
    assert result.checked > 0
    assert not result.findings, _messages(result)


def _first_version_context(version: str, change_kind: str) -> release_gates.Context:
    """One artifact whose only version directory is ``version``, recorded as ``change_kind``."""
    root = Path("extensions") / "connectors" / "example"
    only = Version("connector", root.name, version, root / version)
    record = parse_release_record(
        {
            "api_version": "medialake.release/v1",
            "released_at": date(2026, 10, 1),
            "date_source": "authored",
            "change_kind": change_kind,
            "breaking": change_kind == "breaking",
            "notes": "guardrail fixture",
        }
    )
    return release_gates.Context(
        extensions_root=Path("extensions"),
        artifacts=[Artifact("connector", root.name, root, (only,))],
        records={only.dir: record},
        today=date(2026, 10, 18),
    )


@pytest.mark.parametrize("version", ["1.0.0", "0.3.0", "1.4.2"])
def test_g9_refuses_a_breaking_first_version_of_major_one_or_less(version: str) -> None:
    result = release_gates.gate_g9_semver(_first_version_context(version, "breaking"))

    assert _messages(result) == ["a first version cannot be a breaking change"]


@pytest.mark.parametrize("version", ["2.0.0", "3.1.0"])
def test_g9_allows_a_breaking_first_version_that_replaced_removed_majors(version: str) -> None:
    # The directory's earlier majors were deleted from the tree: its first version is the
    # breaking change that replaced them, and its record may say so.
    assert not release_gates.gate_g9_semver(_first_version_context(version, "breaking")).findings


def test_g9_still_allows_a_first_version_that_is_not_breaking() -> None:
    assert not release_gates.gate_g9_semver(_first_version_context("2.0.0", "feature")).findings
