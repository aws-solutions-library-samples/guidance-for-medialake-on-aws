"""Every shipped schema-bound prompt expands cleanly against the block it depends on.

Publish builds a bound definition's Pegasus fields from its block and refuses a guided
field the block lacks, a vocabulary value with no meaning, or one the block does not
admit. This runs that expansion offline, at test time, against the SHIPPED block body of
the version the prompt's manifest depends on — so a template that would fail its own
publish in every tenant is caught here instead.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from domain.models import PromptContent
from domain.segment_binding import expand_bound_definition

_REPO = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO / "extensions" / "templates" / "resources"
_DESCRIBE = Path(__file__).with_name("_describe_shipped_block.py")


def _latest_block_body(namespace: str) -> Path:
    """The newest shipped schema version declaring ``namespace``."""
    found: list[tuple[tuple[int, ...], Path]] = []
    for body in (_RESOURCES / "schemas").glob("*/*/body.json"):
        data = json.loads(body.read_text())
        if data.get("namespace") == namespace:
            version = tuple(int(p) for p in body.parent.name.split("."))
            found.append((version, body))
    assert found, f"no shipped schema declares {namespace}"
    return max(found)[1]


def _bound_prompts() -> list[Path]:
    out = []
    for body in sorted((_RESOURCES / "prompts").glob("*/*/body.yaml")):
        text = body.read_text()
        if "schemaBinding" in text:
            out.append(body)
    return out


BOUND = _bound_prompts()


def test_the_news_prompts_are_bound():
    names = {p.parent.parent.name for p in BOUND}
    assert {"news-segment-metadata", "news-persona-segment-metadata"} <= names


@pytest.mark.parametrize(
    "body_path", BOUND, ids=[f"{p.parent.parent.name}@{p.parent.name}" for p in BOUND]
)
def test_each_bound_definition_expands_against_its_shipped_block(body_path: Path):
    body = yaml.safe_load(body_path.read_text())
    content = PromptContent.model_validate(_snake(body["draft"]))
    contract = content.output_contract
    assert contract is not None
    for definition in contract.segment_definitions:
        if definition.schema_binding is None:
            continue
        block_body = _latest_block_body(definition.schema_binding.namespace)
        described = json.loads(
            subprocess.run(
                [sys.executable, str(_DESCRIBE), str(block_body)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
        expanded = expand_bound_definition(
            definition, block_id="blk", major=1, block_fields=described
        )
        assert list(expanded.fields) == list(definition.field_guidance)
        assert len(expanded.fields) <= 20


def _snake(value):
    """The templates import sends camelCase; the domain reads snake_case field names.

    Only keys of pydantic models are converted — never the values of opaque maps
    (field guidance keys and vocabulary values are the author's).
    """
    from models import DraftContentRequest  # noqa: PLC0415 — the api tree's request model

    return DraftContentRequest.model_validate(value).model_dump(exclude_unset=True)
