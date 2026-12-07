"""CF template version comparison logic.

Compares a deployed stack version against the current template version
and a minimum supported version to determine the stack version status.

"""

from __future__ import annotations

from typing import Literal

# Current template version shipped with this release
CURRENT_TEMPLATE_VERSION = "1.1.0"

# Minimum version that is still supported (older → unsupported). 1.0.0 trust
# roles lack lambda:GetFunctionConfiguration, which the redrive DLQ URL update
# needs, so they are not supported.
MINIMUM_SUPPORTED_VERSION = "1.1.0"


def _parse_semver(version: str) -> tuple[int, ...]:
    """Parse a semver string into a tuple of ints for comparison.

    Accepts ``"major.minor.patch"`` format. Missing parts default to 0.
    """
    parts = version.strip().split(".")
    result: list[int] = []
    for part in parts:
        try:
            result.append(int(part))
        except (ValueError, TypeError):
            result.append(0)
    # Pad to at least 3 elements
    while len(result) < 3:
        result.append(0)
    return tuple(result)


def compare_stack_version(
    deployed: str,
    current: str | None = None,
    minimum_supported: str | None = None,
) -> Literal["current", "outdated", "unsupported"]:
    """Compare a deployed stack version against current and minimum supported.

    Args:
        deployed: The version string reported by the deployed CF stack.
        current: The current template version (defaults to CURRENT_TEMPLATE_VERSION).
        minimum_supported: The minimum supported version (defaults to MINIMUM_SUPPORTED_VERSION).

    Returns:
        ``"current"`` if deployed >= current,
        ``"outdated"`` if deployed < current but >= minimum_supported,
        ``"unsupported"`` if deployed < minimum_supported.
    """
    if current is None:
        current = CURRENT_TEMPLATE_VERSION
    if minimum_supported is None:
        minimum_supported = MINIMUM_SUPPORTED_VERSION

    deployed_t = _parse_semver(deployed)
    current_t = _parse_semver(current)
    minimum_t = _parse_semver(minimum_supported)

    if deployed_t < minimum_t:
        return "unsupported"
    if deployed_t < current_t:
        return "outdated"
    return "current"
