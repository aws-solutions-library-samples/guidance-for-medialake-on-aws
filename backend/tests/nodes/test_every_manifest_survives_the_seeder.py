"""Every shipped node manifest must validate exactly as the catalog seeder validates it.

The seeder loops over the manifests with a continue-on-error handler
(``seed_catalog/logic.py`` ~line 121): a manifest that fails
``NodeVersionDefinition.model_validate`` is logged and SKIPPED, and the deploy still
reports success. So an invalid manifest does not fail anything a human watches — it
produces a node that is absent from the catalog, and the first symptom is
``PIPE_014 "not registered in the Nodes catalog"`` when someone tries to use it.

That is how ``pipeline-usage-tracking`` shipped with ``category: "utility"``, which is
not a ``NodeCategory``. The deploy was all-green across seven stacks; only the seeder's
own CloudWatch log had the ValidationError, and a catalog listing showed the node simply
missing with no explanation.

Nothing else covered this. ``test_manifest_conformance.py`` checks only a hardcoded
seven-node cohort, and ``seed_catalog/test_logic_with_all_manifests.py`` — despite its
name — synthesizes minimal manifests under ``tmp_path`` and deliberately does not read
the real ones.

This test calls the SAME validator on the SAME files, with the same three fields
stripped first, so it cannot drift from what the seeder will accept.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.models import NodeCategory, NodeVersionDefinition

_REPO_ROOT = Path(__file__).resolve().parents[3]
_MANIFESTS = sorted((_REPO_ROOT / "extensions" / "nodes").glob("*/*/node-manifest.json"))

#: Fields the seeder pops before validating, because it computes or resolves them
#: itself and will not trust the JSON (logic.py, "3. Validate with Pydantic").
_SEEDER_STRIPPED = ("artifact_path", "code_package_digest", "allow_reuse")


def _ids(paths: list[Path]) -> list[str]:
    return [f"{p.parent.parent.name}/{p.parent.name}" for p in paths]


def test_manifests_were_found() -> None:
    """Guard the glob. An empty parametrize passes every case below vacuously."""
    assert len(_MANIFESTS) > 100, f"only found {len(_MANIFESTS)} manifests; the glob is wrong"


@pytest.mark.parametrize("manifest", _MANIFESTS, ids=_ids(_MANIFESTS))
def test_manifest_validates_as_the_seeder_will(manifest: Path) -> None:
    data = json.loads(manifest.read_text(encoding="utf-8"))
    for field in _SEEDER_STRIPPED:
        data.pop(field, None)

    try:
        NodeVersionDefinition.model_validate(data)
    except Exception as exc:  # noqa: BLE001 — surface the seeder's own failure verbatim
        pytest.fail(
            f"{manifest.relative_to(_REPO_ROOT)} would be SKIPPED by the catalog seeder, "
            f"leaving the node absent from the catalog while the deploy still reports "
            f"success:\n{exc}"
        )


@pytest.mark.parametrize("manifest", _MANIFESTS, ids=_ids(_MANIFESTS))
def test_category_is_a_real_category(manifest: Path) -> None:
    """Asserted separately from the model validation above.

    ``category`` is worth its own case because it is the field where an invented value
    reads as entirely plausible — ``utility`` looks like a category and is not one — and
    because the failure message can then name the closed set instead of quoting a
    Pydantic enum error.
    """
    category = json.loads(manifest.read_text(encoding="utf-8")).get("category")
    valid = sorted(c.value for c in NodeCategory)
    assert category in valid, (
        f"{manifest.relative_to(_REPO_ROOT)} declares category {category!r}, which is not "
        f"a NodeCategory. Valid: {', '.join(valid)}"
    )
