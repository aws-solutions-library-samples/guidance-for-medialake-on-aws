"""``GET /models/runtime/packages``: the built-in models the Self-hosted tab offers to install."""

from __future__ import annotations

import shutil

import pytest

from models.runtime.api import deps
from models.runtime.packages import DirectoryPackageCatalog, default_packages_root

from .conftest import PLATFORM_ADMIN
from .test_hub_install import hub  # noqa: F401 - the fixture

pytestmark = pytest.mark.usefixtures("hub")


@pytest.fixture(autouse=True)
def shipped_packages(runtime_api, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real ``extensions/models`` tree, as the bundled ``_packages`` copy is."""
    catalog = DirectoryPackageCatalog(default_packages_root(), deps.registry())
    monkeypatch.setattr(deps, "packages", lambda: catalog)


def _packages(invoke, permissions=None):
    return invoke("GET", "/models/runtime/packages", permissions=permissions or PLATFORM_ADMIN)


def _items(invoke) -> dict[str, dict]:
    resp = _packages(invoke)
    assert resp["statusCode"] == 200, resp
    return {i["modelId"]: i for i in resp["body"]["data"]["items"]}


def test_lists_every_shipped_model_and_no_echo_stub(invoke) -> None:
    items = _items(invoke)
    for wanted in (
        "demucs-htdemucs",
        "allin1-structure",
        "dinov2-vits14-reg-cls",
        "whisper-large-v3-turbo-ct2",
        "moss-transcribe-diarize-0-9b",
        "strands-decider-2b-v21-onnx-q8",
    ):
        assert wanted in items, sorted(items)
    assert not [m for m in items if m.startswith(("audio-stub", "test-"))]


def test_an_entry_says_what_it_is_and_how_it_runs(invoke) -> None:
    demucs = _items(invoke)["demucs-htdemucs"]
    assert demucs["name"] == "Demucs HTDemucs" and demucs["capability"] == "audio"
    assert demucs["license"] == "MIT" and demucs["version"] == "1.0.0"
    assert demucs["serving"]["kind"] == "endpoint"
    assert demucs["serving"]["driver"] == "sagemaker-async"
    assert demucs["serving"]["imageKey"] == "sagemaker-serving-v1#amd64"
    assert demucs["instanceType"] == "ml.g4dn.xlarge"
    assert demucs.get("installation") is None


def test_a_lambda_package_names_its_memory(invoke) -> None:
    dino = _items(invoke)["dinov2-vits14-reg-cls"]["serving"]
    assert dino["kind"] == "lambda" and dino["driver"] == "lambda-container"
    assert dino["memoryMb"] == 4096 and dino["billing"] == "invocation_duration"


def test_the_newest_release_is_offered(invoke, tmp_path, monkeypatch) -> None:
    """With several releases of one model, the catalog offers the numerically newest.

    The shipped tree carries one release per model, so two are built from the shipped
    allin1-structure body; 1.10.0 beats 1.9.0 only under numeric ordering.
    """
    shipped = default_packages_root() / "allin1-structure" / "1.0.0"
    for version in ("1.9.0", "1.10.0"):
        target = tmp_path / "allin1-structure" / version
        shutil.copytree(shipped, target)
        manifest = target / "manifest.yaml"
        manifest.write_text(
            manifest.read_text().replace("  version: 1.0.0\n", f"  version: {version}\n", 1)
        )
    catalog = DirectoryPackageCatalog(tmp_path, deps.registry())
    monkeypatch.setattr(deps, "packages", lambda: catalog)
    assert _items(invoke)["allin1-structure"]["version"] == "1.10.0"


def test_the_platform_bound_intent_router_is_not_offered(invoke) -> None:
    """Search needs it, so the platform installs it itself; nobody picks it from a list."""
    assert "qwen25-05b-search-intent" not in _items(invoke)


def test_needs_platform_models_read(invoke) -> None:
    assert _packages(invoke, permissions="models:read")["statusCode"] == 403
