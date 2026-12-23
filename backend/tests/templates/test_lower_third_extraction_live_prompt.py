"""lower-third-extraction-live-prompt.

The shared prompt's reading rules with prompt caching off, plus the LISTING kind (schedule and
"Later Today" panels are never a name card). The contract and the variables are the shared
prompt's, so they are compared with it.
"""

from __future__ import annotations

import yaml

from tests.shipped_templates import resource_dir

LIVE = "lower-third-extraction-live-prompt"
SHARED = "lower-third-extraction-prompt"


def _load(resource: str, name: str) -> dict:
    return yaml.safe_load((resource_dir(resource, "1.0.0") / name).read_text())


def test_the_prompt_is_not_cached() -> None:
    assert _load(LIVE, "body.yaml")["draft"]["cache"] == "off"


def test_it_names_a_listing_and_refuses_it_as_a_name_card() -> None:
    body = _load(LIVE, "body.yaml")["draft"]["body"]
    assert "(D) LISTING" in body
    for panel in ("TV Schedule", "Later Today", "Coming Up"):
        assert panel in body
    assert "A name inside a LISTING is never a name card" in body
    assert "listing panel (kind D)" in body


def test_it_shares_the_contract_and_variables_of_the_shared_prompt() -> None:
    live, shared = _load(LIVE, "body.yaml")["draft"], _load(SHARED, "body.yaml")["draft"]
    assert live["output"] == shared["output"]
    assert live["variables"] == shared["variables"]
    assert _load(LIVE, "manifest.yaml")["metadata"]["name"] == "Lower Third Extraction (Live)"


def test_the_tenant_prompt_name_differs_from_the_shared_prompt() -> None:
    live = _load(LIVE, "manifest.yaml")["metadata"]
    shared = _load(SHARED, "manifest.yaml")["metadata"]
    assert live["name"] == "Lower Third Extraction (Live)"
    assert live["name"] != shared["name"]
    assert live["kind"] == "prompt"
