"""The built-in package catalog behind previews and installs."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from models.runtime import packages as pkgs
from models.runtime.errors import ErrorCode, ManifestError, StateError
from models.runtime.packages import DirectoryPackageCatalog, default_packages_root

from .paths import MODELS_ROOT, MOSS_MANIFEST, RUNTIME_SRC

MOSS = ("moss-transcribe-diarize-0-9b", "1.0.0")


def test_default_root_in_a_checkout_is_extensions_models() -> None:
    assert not (RUNTIME_SRC / pkgs.BUNDLED_PACKAGES_DIR).exists(), "no copy is checked in"
    assert default_packages_root() == MODELS_ROOT.resolve()


def test_loads_and_validates_moss(real_registry) -> None:
    package = DirectoryPackageCatalog(MODELS_ROOT, real_registry).load(*MOSS)
    assert package.package.metadata.model_id == MOSS[0]
    (ref,) = package.drivers
    assert ref.entry.id == "sagemaker-async" and ref.entry.version == "1.0.0"
    assert ref.image_keys == (("sagemaker-serving-v1", "amd64"),)


@pytest.mark.parametrize(
    ("model_id", "version"),
    [
        ("../moss-transcribe-diarize-0-9b", "1.0.0"),
        ("moss-transcribe-diarize-0-9b", "../1.0.0"),
        ("/etc", "1.0.0"),
        ("Moss", "1.0.0"),
        ("moss-transcribe-diarize-0-9b", "1.0"),
        ("moss-transcribe-diarize-0-9b", "9.9.9"),
        ("nothing-here", "1.0.0"),
    ],
)
def test_unknown_or_unsafe_references_are_not_found(real_registry, model_id, version) -> None:
    with pytest.raises(StateError) as exc:
        DirectoryPackageCatalog(MODELS_ROOT, real_registry).load(model_id, version)
    assert exc.value.code == ErrorCode.NOT_FOUND


def test_a_manifest_under_the_wrong_path_is_refused(tmp_path: Path, real_registry) -> None:
    target = tmp_path / MOSS[0] / "2.0.0" / "manifest.yaml"
    target.parent.mkdir(parents=True)
    shutil.copyfile(MOSS_MANIFEST, target)  # declares 1.0.0
    with pytest.raises(StateError) as exc:
        DirectoryPackageCatalog(tmp_path, real_registry).load(MOSS[0], "2.0.0")
    assert exc.value.code == ErrorCode.NOT_FOUND


def test_an_invalid_manifest_reports_its_own_codes(tmp_path: Path, real_registry) -> None:
    target = tmp_path / MOSS[0] / "1.0.0" / "manifest.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(MOSS_MANIFEST.read_text().replace("license: Apache-2.0", "license: GPL-3.0"))
    with pytest.raises(ManifestError) as exc:
        DirectoryPackageCatalog(tmp_path, real_registry).load(*MOSS)
    assert ErrorCode.LICENSE_DISALLOWED in exc.value.codes


def test_the_bundled_copy_wins_when_present(tmp_path: Path, monkeypatch) -> None:
    fake_module = tmp_path / "runtime" / "packages.py"
    fake_module.parent.mkdir()
    fake_module.write_text("")
    (tmp_path / "runtime" / pkgs.BUNDLED_PACKAGES_DIR).mkdir()
    monkeypatch.setattr(pkgs, "__file__", str(fake_module))
    assert default_packages_root() == (tmp_path / "runtime" / pkgs.BUNDLED_PACKAGES_DIR).resolve()
