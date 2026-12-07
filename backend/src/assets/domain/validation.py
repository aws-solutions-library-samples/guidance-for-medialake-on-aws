"""Asset domain validation — pure Python, no AWS imports."""

from .models import AssetStatus

VALID_STATUS_TRANSITIONS: dict[AssetStatus, list[AssetStatus]] = {
    AssetStatus.DRAFT: [AssetStatus.ACTIVE, AssetStatus.PROCESSING, AssetStatus.DELETED],
    AssetStatus.UPLOADING: [
        AssetStatus.ACTIVE,
        AssetStatus.DRAFT,
        AssetStatus.PROCESSING,
        AssetStatus.ERROR,
        AssetStatus.DELETED,
    ],
    AssetStatus.PROCESSING: [AssetStatus.ACTIVE, AssetStatus.DRAFT, AssetStatus.DELETED],
    AssetStatus.STAGED: [AssetStatus.ACTIVE, AssetStatus.IN_REVIEW, AssetStatus.DELETED],
    AssetStatus.ACTIVE: [AssetStatus.PUBLISHED, AssetStatus.ARCHIVED, AssetStatus.DELETED],
    AssetStatus.PUBLISHED: [AssetStatus.ACTIVE, AssetStatus.ARCHIVED, AssetStatus.DELETED],
    AssetStatus.IN_REVIEW: [
        AssetStatus.APPROVED,
        AssetStatus.ACTIVE,
        AssetStatus.DRAFT,
        AssetStatus.DELETED,
    ],
    AssetStatus.APPROVED: [
        AssetStatus.PUBLISHED,
        AssetStatus.ACTIVE,
        AssetStatus.ARCHIVED,
        AssetStatus.DELETED,
    ],
    AssetStatus.QUARANTINED: [AssetStatus.ACTIVE, AssetStatus.DELETED],
    AssetStatus.ARCHIVED: [AssetStatus.ACTIVE, AssetStatus.DELETED],
    AssetStatus.DELETED: [AssetStatus.DRAFT, AssetStatus.ACTIVE, AssetStatus.PUBLISHED],
    AssetStatus.ERROR: [AssetStatus.DRAFT, AssetStatus.PROCESSING, AssetStatus.DELETED],
}


def validate_status_transition(current: AssetStatus, target: AssetStatus) -> bool:
    """Check if a status transition is allowed.

    Args:
        current: The current asset status.
        target: The desired target status.

    Returns:
        True if the transition is valid, False otherwise.
    """
    return target in VALID_STATUS_TRANSITIONS.get(current, [])


def normalize_tags(tags: list[str]) -> list[str]:
    """Normalize and deduplicate tags.

    Lowercases, strips whitespace, removes empty strings, and deduplicates.

    Args:
        tags: List of tag strings.

    Returns:
        Sorted, deduplicated list of normalized tags.
    """
    normalized = set()
    for tag in tags:
        tag = tag.strip().lower()
        if tag:
            normalized.add(tag)
    return sorted(normalized)
