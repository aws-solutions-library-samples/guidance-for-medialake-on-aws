"""A saved match: one collection rule registered with Search. Pure, no AWS imports.

Collections owns the rule and its version. Search stores the rule document under an
``ownerRef`` (``collection:{collectionId}:rule:{ruleId}``), compiles it to a query and keeps that
query in the tenant's percolator index. This module holds the identity, the record and the
percolator document; the table and the index are in ``infra``.

``saved_match_version`` is the owner's rule version. It orders registrations: a lower version
never replaces a higher one, an equal version with the same rule is a repeat, and an equal
version with a different rule is a conflict.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from domain.rule_document import RuleDocument, RuleViolation, ViolationCode
from domain.rule_query import compile_rule

from shared_utilities.exceptions import MediaLakeError, ValidationError

__all__ = [
    "DEFAULT_TENANT_LIMIT",
    "MAX_RULE_BYTES",
    "OWNER_REF_PATTERN",
    "SavedMatchLimitExceeded",
    "SavedMatchRecord",
    "SavedMatchVersionConflict",
    "FAILURE_FIELD_REMOVED",
    "FAILURE_RULE_INVALID",
    "canonical_rule",
    "classify_failure",
    "parse_owner_ref",
    "percolator_document",
    "registration_hash",
    "saved_match_id",
]

#: Saved matches per tenant when no setting says otherwise (design: 500).
DEFAULT_TENANT_LIMIT = 500

#: The stored rule document. A valid rule has at most 20 leaves, so this is far above any real
#: rule and stops a request from putting an arbitrary blob in the table.
MAX_RULE_BYTES = 32 * 1024

#: Why a stored rule stopped validating: a field it tests left the rule field catalog.
FAILURE_FIELD_REMOVED = "FIELD_REMOVED"
#: Any other reason the stored rule no longer validates (an operator or value the catalog dropped).
FAILURE_RULE_INVALID = "RULE_INVALID"

_ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
#: ``collection:{collectionId}:rule:{ruleId}``. Ids are alphanumerics, ``_`` and ``-``, so the
#: ``:`` separators are unambiguous and the whole ref is safe in a key and a URL path.
OWNER_REF_PATTERN = re.compile(rf"^collection:(?P<collection_id>{_ID}):rule:(?P<rule_id>{_ID})$")


class SavedMatchLimitExceeded(MediaLakeError):
    """The tenant already holds the most saved matches it may (409, ``SAVED_MATCH_LIMIT_EXCEEDED``)."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"This tenant already has {limit} saved matches, the most it may have.",
            error_code="SAVED_MATCH_LIMIT_EXCEEDED",
            status_code=409,
            details={"limit": limit},
        )


class SavedMatchVersionConflict(MediaLakeError):
    """The version is older than the stored one, or equal with a different rule (409)."""

    def __init__(self, message: str, stored_version: int) -> None:
        super().__init__(
            message,
            error_code="SAVED_MATCH_VERSION_CONFLICT",
            status_code=409,
            details={"storedVersion": stored_version},
        )


def parse_owner_ref(owner_ref: str) -> tuple[str, str]:
    """``(collection_id, rule_id)`` of an ownerRef.

    Raises:
        ValidationError: ``owner_ref`` is not ``collection:{collectionId}:rule:{ruleId}``.
    """
    match = OWNER_REF_PATTERN.match(owner_ref or "")
    if match is None:
        raise ValidationError(
            "ownerRef must be collection:{collectionId}:rule:{ruleId}", field="ownerRef"
        )
    return match["collection_id"], match["rule_id"]


def saved_match_id(tenant_id: str, owner_ref: str) -> str:
    """The saved match's id, the same for one tenant's ownerRef every time.

    Deterministic so a repeated registration, a re-registration and a deletion all name the
    same percolator document, and so two tenants never share an id for the same ownerRef.
    """
    digest = hashlib.sha256(f"{tenant_id}\x00{owner_ref}".encode()).hexdigest()
    return f"sm_{digest[:32]}"


def canonical_rule(rule: dict[str, Any]) -> str:
    """The rule document as stable JSON, so two equal rules compare equal as strings."""
    return json.dumps(rule, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class SavedMatchRecord:
    """One stored saved match.

    Attributes:
        tenant_id: The tenant.
        owner_ref: ``collection:{collectionId}:rule:{ruleId}``.
        saved_match_id: :func:`saved_match_id` of the two above.
        target: ``asset`` or ``entity``.
        saved_match_version: The owner's rule version.
        rule_json: The validated rule document, canonical JSON.
        failure_reason: Set once the stored rule stopped validating (``FIELD_REMOVED`` or
            ``RULE_INVALID``). A failed saved match has no percolator document and adds nothing;
            a new version replaces the row and clears it.
        failed_fields: The catalog fields the rule names that no longer exist.
    """

    tenant_id: str
    owner_ref: str
    saved_match_id: str
    target: str
    saved_match_version: int
    rule_json: str
    failure_reason: str | None = None
    failed_fields: tuple[str, ...] = ()

    def rule(self) -> dict[str, Any]:
        return json.loads(self.rule_json)


def classify_failure(violations: Iterable[RuleViolation]) -> tuple[str, tuple[str, ...]]:
    """``(reason, fields)`` for a stored rule that no longer validates.

    ``FIELD_REMOVED`` with the sorted field ids when the rule names fields the catalog dropped,
    otherwise ``RULE_INVALID`` with no fields.
    """
    fields = sorted(
        {v.field_id for v in violations if v.code is ViolationCode.UNKNOWN_FIELD and v.field_id}
    )
    if fields:
        return FAILURE_FIELD_REMOVED, tuple(fields)
    return FAILURE_RULE_INVALID, ()


def registration_hash(query: dict[str, Any], mapping_signature: str) -> str:
    """What a registration was built from: the stored query and the mapping it was built for.

    Equal hashes mean re-registering would write the same query against the same mapping.
    """
    payload = json.dumps(
        {"query": query, "mapping": mapping_signature}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def percolator_document(
    record: SavedMatchRecord,
    document: RuleDocument,
    registered_at: str,
    mapping_signature: str,
) -> dict[str, Any]:
    """The percolator document of a saved match.

    The stored query is the compiled rule inside a ``document_kind`` filter, so an asset rule
    never matches an entity document sharing a field name. ``tenant_id`` is set on the
    document as well as implied by the index.
    """
    query = {
        "bool": {
            "filter": [
                {"term": {"document_kind": record.target}},
                compile_rule(document),
            ]
        }
    }
    return {
        "query": query,
        "tenant_id": record.tenant_id,
        "saved_match_id": record.saved_match_id,
        "owner_ref": record.owner_ref,
        "saved_match_target": record.target,
        "saved_match_version": record.saved_match_version,
        "registration_hash": registration_hash(query, mapping_signature),
        "registered_at": registered_at,
    }
