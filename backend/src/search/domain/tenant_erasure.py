"""The acknowledgement Search sends when a deleted tenant's saved-match and search-config data is gone.

Pure: no AWS imports. Audit's verifier waits for ``TenantDataErased`` from every domain in
``audit.domain.erasure_verification.EXPECTED_ERASURE_DOMAINS``; Search's is
``search-saved-matches``. The contract is ``contracts/events/tenant-data-erased.schema.json``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar

from domain.saved_match_events import SOURCE

#: The domain name Search acknowledges with. It is in ``EXPECTED_ERASURE_DOMAINS``.
ERASURE_DOMAIN = "search-saved-matches"
ERASURE_CONTRACT_VERSION = "1"

#: Keys of ``counts`` in the acknowledgement. Counts are what the acknowledging run deleted; a
#: run that resumes an earlier one counts only its own share.
COUNT_SAVED_MATCHES = "saved_match_rows"
COUNT_MATCH_STATE = "match_state_rows"
COUNT_INDEX_DELETED = "percolator_index_deleted"
COUNT_SEARCH_CONFIG = "search_config_rows"


@dataclass
class TenantDataErased:
    """One domain finished erasing a deleted tenant's data."""

    tenant_id: str
    counts: dict[str, int]
    domain: str = ERASURE_DOMAIN
    erasure_contract_version: str = ERASURE_CONTRACT_VERSION
    erased_at: str = ""
    source: str = field(default=SOURCE, init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }
