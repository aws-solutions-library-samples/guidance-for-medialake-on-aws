"""The seeder marks the versions ``extensions/nodes/retired.yaml`` lists as deprecated.

A retired version calls an API the platform no longer serves; deprecated with its
replacement, range resolution skips it and pipeline validation refuses a pin (PIPE_036).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from nodes.workers.seed_catalog.logic import (
    RETIRED_FILE,
    apply_retirements,
    load_retirements,
)

REPO_ROOT = Path(__file__).resolve().parents[5]


@dataclass
class _Row:
    version: str
    deprecated: bool = False
    deprecation_message: str | None = None
    replaced_by: str | None = None


@dataclass
class _FakeRepo:
    rows: dict[str, list[_Row]]
    calls: list[tuple] = field(default_factory=list)

    def list_versions(self, node_id):
        return self.rows.get(node_id, [])

    def update_version_governance(
        self, node_id, version, *, deprecated, deprecation_message=None, replaced_by=None
    ):
        self.calls.append((node_id, version, deprecated, replaced_by))
        for row in self.rows[node_id]:
            if row.version == version:
                row.deprecated = deprecated
                row.deprecation_message = deprecation_message
                row.replaced_by = replaced_by


def _write(base: Path, data: dict) -> None:
    (base / RETIRED_FILE).write_text(json.dumps(data), encoding="utf-8")


def _manifests(base: Path, *node_ids: str) -> list[Path]:
    paths = []
    for node_id in node_ids:
        path = base / node_id / "1.0.0" / "node-manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
        paths.append(path)
    return paths


RETIRED = {
    "nodes": {
        "collect-entities": {
            "versions": ["1.1.0", "1.2.0"],
            "replacement": "1.2.1",
            "reason": "It calls a removed route.",
        }
    }
}


def test_listed_versions_become_deprecated_with_their_replacement(tmp_path):
    _write(tmp_path, RETIRED)
    repo = _FakeRepo({"collect-entities": [_Row("1.1.0"), _Row("1.2.0"), _Row("1.2.1")]})

    changed = apply_retirements(repo, tmp_path, _manifests(tmp_path, "collect-entities"))

    assert changed == 2
    by_version = {r.version: r for r in repo.rows["collect-entities"]}
    assert by_version["1.2.0"].deprecated is True
    assert by_version["1.2.0"].replaced_by == "1.2.1"
    assert by_version["1.2.0"].deprecation_message == (
        "Retired: It calls a removed route. Use 1.2.1 or later."
    )
    assert by_version["1.2.1"].deprecated is False


def test_a_second_seed_writes_nothing(tmp_path):
    _write(tmp_path, RETIRED)
    repo = _FakeRepo({"collect-entities": [_Row("1.1.0"), _Row("1.2.0"), _Row("1.2.1")]})
    manifests = _manifests(tmp_path, "collect-entities")
    apply_retirements(repo, tmp_path, manifests)
    repo.calls.clear()

    assert apply_retirements(repo, tmp_path, manifests) == 0
    assert repo.calls == []


def test_removing_an_entry_revives_the_version(tmp_path):
    repo = _FakeRepo(
        {
            "collect-entities": [
                _Row("1.2.0", True, "Retired: x. Use 1.2.1 or later.", "1.2.1"),
                _Row("1.2.1"),
            ]
        }
    )
    _write(tmp_path, {"nodes": {}})

    assert apply_retirements(repo, tmp_path, _manifests(tmp_path, "collect-entities")) == 1
    assert repo.rows["collect-entities"][0].deprecated is False
    assert repo.rows["collect-entities"][0].replaced_by is None


def test_a_version_deprecated_another_way_is_left_alone(tmp_path):
    # No replaced_by: deprecated by an admin, not by retired.yaml.
    repo = _FakeRepo({"face-suggest": [_Row("1.0.0", True, "admin said so")]})
    _write(tmp_path, {"nodes": {}})

    assert apply_retirements(repo, tmp_path, _manifests(tmp_path, "face-suggest")) == 0
    assert repo.rows["face-suggest"][0].deprecated is True


def test_a_missing_file_is_not_an_empty_list(tmp_path):
    assert load_retirements(tmp_path) is None


def test_a_missing_file_never_revives_a_retired_version(tmp_path):
    """A bundle staged without retired.json must not clear what the last seed applied."""
    repo = _FakeRepo(
        {
            "collect-entities": [
                _Row("1.2.0", True, "Retired: x. Use 1.2.1 or later.", "1.2.1"),
                _Row("1.2.1"),
            ]
        }
    )
    assert apply_retirements(repo, tmp_path, _manifests(tmp_path, "collect-entities")) == 0
    assert repo.rows["collect-entities"][0].deprecated is True
    assert repo.calls == []


def test_shipped_retired_yaml_names_shipped_versions():
    """The shipped list parses the way the seeder reads it and names only shipped versions.

    Every node ships one version today, so there is nothing to retire and the list is
    empty; each entry added later is checked here without a change to this test.
    """
    import yaml

    data = yaml.safe_load((REPO_ROOT / "extensions/nodes/retired.yaml").read_text())
    assert isinstance(data["nodes"], dict)
    for node_id, entry in data["nodes"].items():
        nodes_dir = REPO_ROOT / "extensions" / "nodes" / node_id
        for version in [*entry["versions"], entry["replacement"]]:
            assert (nodes_dir / str(version) / "node-manifest.json").is_file(), (node_id, version)
        assert entry["replacement"] not in entry["versions"]
