"""Registry CI check over the REAL production registry.

Per acceptance state:

* ``future`` — metadata only: no config schema, adapters or image contracts, no schema
  directory and no driver package; and no repository manifest references it.
* ``planned`` — capabilities, image contracts and a config schema file that is a valid
  2020-12 JSON schema with ``additionalProperties: false``.
* ``experimental`` / ``accepted`` — additionally a control adapter under
  ``backend/src/models/runtime/drivers/<id>/`` that imports as a concrete
  :class:`RuntimeDriver` for that ID.
* ``accepted`` — additionally ``<id>/acceptance.md`` with every template section filled
  and no ``TODO`` left.

The registry also never carries the test-only ``fake-local`` driver.
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest
import yaml

from models.runtime.driver_registry import DriverEntry
from models.runtime.drivers.base import RuntimeDriver
from models.runtime.drivers.registry_dispatch import import_control_adapter

from .paths import MODELS_ROOT, REAL_REGISTRY, REPO_ROOT, RUNTIME_SRC

REGISTRY_DIR = REAL_REGISTRY.parent
TEMPLATE = REGISTRY_DIR / "acceptance.template.md"

#: The acceptance record's required sections, in template order.
REQUIRED_SECTIONS = (
    "Security review",
    "Lifecycle and cleanup",
    "Conformance",
    "Contract tests",
    "Failure injection",
    "Live install, invoke, upgrade and uninstall",
    "Reviewer sign-off",
)

#: experimental driver → why its Models Service invocation adapter is not declared yet.
#: A ceiling: an entry that is no longer experimental, or now declares the adapter, fails.
INVOCATION_ADAPTER_PENDING: dict[str, str] = {}


def _by_state(registry, *states: str) -> list[DriverEntry]:
    return [e for e in registry.entries if e.acceptance in states]


def _package_dir(entry: DriverEntry) -> Path:
    return RUNTIME_SRC / "drivers" / entry.id.replace("-", "_")


def acceptance_record_problems(path: Path) -> list[str]:
    """Why ``path`` is not a complete acceptance record (empty list: complete)."""
    if not path.is_file():
        return [f"{path.name} is missing"]
    text = path.read_text(encoding="utf-8")
    sections = dict(re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", text, flags=re.M | re.S))
    problems = [f"section '{s}' is missing" for s in REQUIRED_SECTIONS if s not in sections]
    problems += [
        f"section '{s}' is empty"
        for s in REQUIRED_SECTIONS
        if s in sections and not re.sub(r"<!--.*?-->", "", sections[s], flags=re.S).strip()
    ]
    if "TODO" in re.sub(r"<!--.*?-->", "", text, flags=re.S):
        problems.append("a TODO placeholder is left")
    return problems


# ---------------------------------------------------------------------------
# The file itself
# ---------------------------------------------------------------------------


def test_registry_parses_and_names_each_driver_once(real_registry) -> None:
    raw = yaml.safe_load(REAL_REGISTRY.read_text(encoding="utf-8"))
    assert len(raw["drivers"]) == len(real_registry.entries)
    assert len({e.id for e in real_registry.entries}) == len(real_registry.entries)


def test_the_fake_driver_never_reaches_the_production_registry(real_registry) -> None:
    assert "fake-local" not in real_registry.driver_ids
    assert "fake_local" not in REAL_REGISTRY.read_text(encoding="utf-8")
    assert "tests." not in REAL_REGISTRY.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Per state
# ---------------------------------------------------------------------------


def test_future_drivers_are_metadata_only(real_registry) -> None:
    for entry in _by_state(real_registry, "future"):
        assert entry.config_schema is None, entry.label
        assert entry.control_adapter is None and entry.invocation_adapter is None, entry.label
        assert entry.image_contracts == [], entry.label
        assert not (REGISTRY_DIR / entry.id).exists(), f"{entry.label} has a schema directory"
        assert not _package_dir(entry).exists(), f"{entry.label} has a driver package"


def test_planned_and_later_declare_capabilities_contracts_and_a_valid_schema(real_registry) -> None:
    entries = _by_state(real_registry, "planned", "experimental", "accepted")
    assert entries
    for entry in entries:
        assert entry.image_contracts, entry.label
        assert (REGISTRY_DIR / entry.config_schema).is_file(), entry.label
        schema = real_registry.config_schema(entry)  # raises unless a valid 2020-12 schema
        assert schema.get("type") == "object", entry.label
        assert schema.get("additionalProperties") is False, entry.label
        for name, prop in schema.get("properties", {}).items():
            flag = prop.get("placementOverridable", False)
            assert isinstance(flag, bool), f"{entry.label}: {name}.placementOverridable"


def test_no_stray_schema_files(real_registry) -> None:
    declared = {e.config_schema for e in real_registry.entries if e.config_schema}
    on_disk = {p.relative_to(REGISTRY_DIR).as_posix() for p in REGISTRY_DIR.glob("*/*.schema.json")}
    assert on_disk == declared


def test_experimental_and_accepted_have_an_importable_control_adapter(real_registry) -> None:
    for entry in _by_state(real_registry, "experimental", "accepted"):
        module = entry.control_adapter.partition(":")[0]
        assert module == f".drivers.{entry.id.replace('-', '_')}", (
            f"{entry.label}: the control adapter lives under backend/src/models/runtime/drivers/<id>/"
        )
        cls = import_control_adapter(entry)
        assert issubclass(cls, RuntimeDriver) and not inspect.isabstract(cls), entry.label


def test_driver_packages_belong_to_installable_drivers(real_registry) -> None:
    allowed = {_package_dir(e).name for e in _by_state(real_registry, "experimental", "accepted")}
    packages = {
        p.name
        for p in (RUNTIME_SRC / "drivers").iterdir()
        if p.is_dir() and p.name != "__pycache__"
    }
    assert packages <= allowed, (
        f"driver code for a non-installable or unregistered driver: {packages - allowed}"
    )


def test_invocation_adapters_or_a_reasoned_pending_entry(real_registry) -> None:
    for entry in _by_state(real_registry, "experimental", "accepted"):
        if entry.invocation_adapter is not None:
            path = REPO_ROOT / entry.invocation_adapter
            assert path.is_file(), f"{entry.label}: {entry.invocation_adapter} does not exist"
            assert entry.id not in INVOCATION_ADAPTER_PENDING, f"{entry.label}: stale pending entry"
        else:
            assert entry.acceptance == "experimental", f"{entry.label}: accepted needs the adapter"
            assert INVOCATION_ADAPTER_PENDING.get(entry.id, "").strip(), entry.label
    experimental = {e.id for e in _by_state(real_registry, "experimental")}
    assert set(INVOCATION_ADAPTER_PENDING) <= experimental, "stale INVOCATION_ADAPTER_PENDING entry"


def test_accepted_drivers_carry_a_complete_acceptance_record(real_registry) -> None:
    for entry in _by_state(real_registry, "accepted"):
        problems = acceptance_record_problems(REGISTRY_DIR / entry.id / "acceptance.md")
        assert not problems, f"{entry.label}: {problems}"


def test_only_accepted_drivers_carry_an_acceptance_record(real_registry) -> None:
    accepted = {e.id for e in _by_state(real_registry, "accepted")}
    records = {p.parent.name for p in REGISTRY_DIR.glob("*/acceptance.md")}
    assert records <= accepted


# ---------------------------------------------------------------------------
# The acceptance template and its checker
# ---------------------------------------------------------------------------


def test_the_template_has_every_section_in_order() -> None:
    headings = re.findall(r"^## (.+)$", TEMPLATE.read_text(encoding="utf-8"), flags=re.M)
    assert tuple(headings) == REQUIRED_SECTIONS


def test_the_unfilled_template_is_not_a_complete_record() -> None:
    assert "a TODO placeholder is left" in acceptance_record_problems(TEMPLATE)


def test_a_filled_record_passes_and_a_missing_section_fails(tmp_path) -> None:
    text = TEMPLATE.read_text(encoding="utf-8").replace("TODO", "evidence: job 123")
    good = tmp_path / "good.md"
    good.write_text(text)
    assert acceptance_record_problems(good) == []
    bad = tmp_path / "bad.md"
    bad.write_text(text.replace("## Failure injection", "## Something else"))
    assert "section 'Failure injection' is missing" in acceptance_record_problems(bad)


# ---------------------------------------------------------------------------
# Repository manifests
# ---------------------------------------------------------------------------


def _manifests() -> list[Path]:
    return sorted(MODELS_ROOT.glob("*/*/manifest.yaml"))


def test_there_is_at_least_one_model_package() -> None:
    assert _manifests()


@pytest.mark.parametrize("manifest", _manifests(), ids=lambda p: f"{p.parts[-3]}@{p.parts[-2]}")
def test_no_manifest_references_a_future_driver(real_registry, manifest) -> None:
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    future = {e.id for e in _by_state(real_registry, "future")}
    named = {d["driver"] for d in data["spec"]["runtime"]["drivers"]}
    assert not named & future, f"{manifest}: references future driver(s) {named & future}"


def test_schema_files_are_canonical_json() -> None:
    for path in REGISTRY_DIR.glob("*/*.schema.json"):
        json.loads(path.read_text(encoding="utf-8"))
