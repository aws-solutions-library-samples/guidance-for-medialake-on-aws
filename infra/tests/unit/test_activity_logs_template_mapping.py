"""The activity-logs index must not map every event's payload field by field.

Both activity gateways (``backend/src/audit/workers/index_audit_events/search_gateway.py``
and ``backend/src/audit/workers/retry_index/search_gateway.py``,
``_build_activity_document``) copy every detail key that is not promoted to the top level
into ``metadata``. Mapped ``dynamic: True``, the index's field count became the union of
every event shape ever published and crossed OpenSearch's 1,000-field limit on a test deployment:
from then on every event carrying a key the mapping had not seen — pipeline and node
events above all — was rejected with 400 ("Limit of total fields [1000] has been
exceeded") and cycled through the audit retry queue, about 1,400 failures an hour.

``audit-logs`` hit the same limit with ``detail`` and was fixed by mapping it
``dynamic: False``, which keeps the payload in ``_source`` without adding fields. These
tests hold ``activity-logs`` to the same decision.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from constants import OpenSearch as OsConst

_REPO = Path(__file__).resolve().parents[3]

#: Every module that reads the activity stream back. None filters, sorts or aggregates on a
#: `metadata.*` path, which is why leaving `metadata` unmapped loses nothing.
_ACTIVITY_WRITERS = (
    _REPO / "backend/src/audit/workers/index_audit_events/search_gateway.py",
    _REPO / "backend/src/audit/workers/retry_index/search_gateway.py",
)


@pytest.fixture(scope="module")
def mappings() -> dict:
    return OsConst.ACTIVITY_LOGS_TEMPLATE_BODY["template"]["mappings"]


class TestMetadataDoesNotGrowTheMapping:
    def test_the_top_level_mapping_stays_strict(self, mappings):
        """Unmapping `metadata` must not be done by loosening the whole document."""
        assert mappings["dynamic"] == "strict"

    def test_metadata_is_not_dynamically_mapped(self, mappings):
        assert mappings["properties"]["metadata"] == {"type": "object", "dynamic": False}

    @pytest.mark.parametrize("path", _ACTIVITY_WRITERS, ids=lambda p: p.parent.name)
    def test_the_writers_still_put_the_payload_in_metadata(self, path):
        """The mapping decision is about what these writers produce; if they stop writing
        `metadata`, this test should be rewritten rather than left asserting a habit."""
        assert '"metadata": {k: v for k, v in detail.items()' in path.read_text(encoding="utf-8")

    def test_nothing_queries_a_metadata_path(self):
        """No backend or frontend module reads the activity stream by a metadata field."""
        offenders = []
        for root in ("backend/src", "frontend/src"):
            for path in (_REPO / root).rglob("*"):
                if path.suffix not in {".py", ".ts", ".tsx"} or "test" in path.name:
                    continue
                if "node_modules" in path.parts or ".venv" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                if "activity-logs-read" in text and "metadata." in text:
                    offenders.append(str(path.relative_to(_REPO)))
        assert offenders == []

    def test_the_live_index_is_converged_with_the_same_mapping(self):
        """A template governs index CREATION only; the live write index gets this through
        the provisioner's put_mapping, so the rollover spec must carry these mappings."""
        source = (
            Path(__file__).resolve().parents[2] / "constructs" / "data" / "search_platform.py"
        ).read_text(encoding="utf-8")
        assert 'OsConst.ACTIVITY_LOGS_TEMPLATE_BODY["template"]["mappings"]' in source
