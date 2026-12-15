"""Tests for event_constants module — EventSources and EventTypes.

Event constants are well-formed strings.
"""

from __future__ import annotations

import re
from typing import ClassVar

from shared_utilities.event_constants import EventSources, EventTypes


def _get_public_attrs(cls: type) -> dict[str, str]:
    """Return {name: value} for all public class attributes (no dunders)."""
    return {k: v for k, v in vars(cls).items() if not k.startswith("_") and isinstance(v, str)}


class TestEventSources:
    """Verify EventSources constants are well-formed."""

    def test_all_sources_are_non_empty_strings(self):
        """Every EventSources attribute is a non-empty string."""
        attrs = _get_public_attrs(EventSources)
        assert len(attrs) > 0, "EventSources has no public attributes"
        for name, value in attrs.items():
            assert isinstance(value, str) and len(value) > 0, (
                f"EventSources.{name} must be a non-empty string, got {value!r}"
            )

    def test_all_sources_match_media_lake_pattern(self):
        """Every source matches the 'media-lake.*' pattern.

        one string attribute per domain.
        """
        pattern = re.compile(r"^media-lake\.\w[\w-]*$")
        for name, value in _get_public_attrs(EventSources).items():
            assert pattern.match(value), (
                f"EventSources.{name}={value!r} does not match 'media-lake.*'"
            )

    def test_no_duplicate_source_values(self):
        """No two EventSources attributes share the same value."""
        attrs = _get_public_attrs(EventSources)
        values = list(attrs.values())
        assert len(values) == len(set(values)), "Duplicate values in EventSources"


class TestEventTypes:
    """Verify EventTypes constants are well-formed."""

    def test_all_types_are_non_empty_strings(self):
        """Every EventTypes attribute is a non-empty string."""
        attrs = _get_public_attrs(EventTypes)
        assert len(attrs) > 0, "EventTypes has no public attributes"
        for name, value in attrs.items():
            assert isinstance(value, str) and len(value) > 0, (
                f"EventTypes.{name} must be a non-empty string, got {value!r}"
            )

    def test_all_types_match_pascal_case_pattern(self):
        """Every type matches PascalCase pattern [A-Z][a-zA-Z]+.

        one string attribute per event type.
        """
        pattern = re.compile(r"^[A-Z][a-zA-Z]+$")
        for name, value in _get_public_attrs(EventTypes).items():
            assert pattern.match(value), f"EventTypes.{name}={value!r} does not match PascalCase"

    def test_no_duplicate_type_values(self):
        """No two EventTypes attributes share the same value."""
        attrs = _get_public_attrs(EventTypes)
        values = list(attrs.values())
        assert len(values) == len(set(values)), "Duplicate values in EventTypes"


class TestNoDeprecatedAliases:
    """Verify deprecated metaclass aliases are not present."""

    def test_no_deprecated_sources_meta(self):
        assert not hasattr(EventSources, "_DeprecatedSourcesMeta")

    def test_no_deprecated_types_meta(self):
        assert not hasattr(EventTypes, "_DeprecatedTypesMeta")


# ===========================================================================
# Agent Fabric event constants (the messages emitted so far).
# Source media-lake.agents; detail-types are the message names.
# ===========================================================================


class TestAgentFabricEventConstants:
    """EventSources.AGENTS and the initial EventTypes constants exist."""

    #: The messages emitted so far.
    _C6_INITIAL_TYPES: ClassVar[dict[str, str]] = {
        "AGENT_CREATED": "AgentCreated",
        "AGENT_VERSION_PUBLISHED": "AgentVersionPublished",
        "AGENT_DELETED": "AgentDeleted",
        "SKILL_CREATED": "SkillCreated",
        "SKILL_VERSION_PUBLISHED": "SkillVersionPublished",
        "SKILL_DELETED": "SkillDeleted",
        "MODEL_PROFILE_CHANGED": "ModelProfileChanged",
        "TENANT_AGENT_POLICY_UPDATED": "TenantAgentPolicyUpdated",
        "AGENT_TASK_COMPLETED": "AgentTaskCompleted",
        "AGENT_HUMAN_REVIEW_NEEDED": "AgentHumanReviewNeeded",
        "AGENT_INTERRUPT_OPENED": "AgentInterruptOpened",
        "AGENT_INTERRUPT_RESOLVED": "AgentInterruptResolved",
        "AGENT_AUDIT_RECORDED": "AgentAuditRecorded",
    }

    def test_event_sources_for_c6(self):
        """The agents domain has a single source string, media-lake.agents."""
        assert EventSources.AGENTS == "media-lake.agents"

    def test_event_types_for_c6(self):
        """Every initial message name is a well-formed EventTypes constant."""
        for attr, value in self._C6_INITIAL_TYPES.items():
            assert getattr(EventTypes, attr, None) == value, (
                f"EventTypes.{attr} must equal {value!r}"
            )
