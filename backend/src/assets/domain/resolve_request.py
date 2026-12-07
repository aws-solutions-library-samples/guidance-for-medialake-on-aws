"""Resolve request models — an ordered acceptance list, not a single purpose."""

from __future__ import annotations

from enum import StrEnum

from domain.purposes import UnknownPurposeError, expand_accepts
from pydantic import Field, field_validator, model_validator

from shared_utilities.models import BaseRequest


class ComponentsMode(StrEnum):
    """How much of the winning representation to describe."""

    #: The single entry-point component (the manifest, the index, or the sole file).
    PRIMARY = "primary"
    #: Every component, so a caller can process a package track by track.
    ALL = "all"


class ResolveRequest(BaseRequest):
    """Resolve one asset to bytes.

    ``accepts`` is an ordered preference list — each entry either an exact
    ``type/subtype`` or a bare ``type`` standing for all of its subtypes. The first
    entry with an eligible representation wins and the response names it, so a caller
    can tell it got its second choice. See :mod:`domain.resolver`.

    ``sign`` exists so a caller can take a cheap inventory. A consumer that will
    fetch one of forty components should not pay to mint forty URLs, and a URL minted
    now expires on a schedule the caller does not control — so signing is opt-out,
    and the response always carries ``uri`` regardless.
    """

    accepts: list[str]
    constraints: dict = Field(default_factory=dict)
    components: ComponentsMode = ComponentsMode.PRIMARY
    sign: bool = True

    @field_validator("accepts")
    @classmethod
    def _accepts_are_registered(cls, value: list[str]) -> list[str]:
        """Reject an unregistered purpose here rather than resolving to nothing.

        "No representation matched" and "you named a purpose that does not exist"
        need different fixes, so they must not share an outcome. A typo that resolved
        to ``no_match`` would send the caller looking at their asset.
        """
        try:
            expand_accepts(value)
        except UnknownPurposeError as exc:
            raise ValueError(str(exc)) from exc
        return value


class ResolveFrameRequest(BaseRequest):
    """Resolve a single frame of a ``frame_sequence`` / ``sprite_index`` representation."""

    accepts: list[str]
    frame_number: int | None = None
    timecode: float | None = None

    @field_validator("accepts")
    @classmethod
    def _accepts_are_registered(cls, value: list[str]) -> list[str]:
        try:
            expand_accepts(value)
        except UnknownPurposeError as exc:
            raise ValueError(str(exc)) from exc
        return value

    @model_validator(mode="after")
    def _one_of(self) -> ResolveFrameRequest:
        if self.frame_number is None and self.timecode is None:
            raise ValueError("one of frameNumber or timecode is required")
        return self
