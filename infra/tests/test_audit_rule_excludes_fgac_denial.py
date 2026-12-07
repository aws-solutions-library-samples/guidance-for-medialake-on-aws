"""The audit capture rule must not route FgacDenial, which the audit indexer publishes."""

from __future__ import annotations

import re
from pathlib import Path

from constants import OpenSearch

_ROOT = Path(__file__).resolve().parents[2]
_STACK = (_ROOT / "infra" / "stacks" / "audit_service_stack.py").read_text()
_EVENTS = (_ROOT / "backend" / "src" / "audit" / "domain" / "events.py").read_text()


def test_constant_matches_the_published_detail_type() -> None:
    assert f'default="{OpenSearch.EVENT_TYPE_FGAC_DENIAL}"' in _EVENTS


def test_rule_excludes_fgac_denial_by_detail_type_not_source() -> None:
    rule = _STACK.split('"AllDomainEventsRule"', 1)[1].split("targets=", 1)[0]
    assert re.search(
        r"detail_type=events\.Match\.anything_but\(\s*OsConst\.EVENT_TYPE_FGAC_DENIAL", rule
    )
    assert 'source=events.Match.prefix("media-lake.")' in rule
