"""The representation purpose vocabulary, shared by the assets and schema services.

A representation's purpose is ``type/subtype`` (``proxy/video``, ``master/audio``). The
assets service owns the registry of registered pairs (``assets/domain/purposes.py``); the
first level lives here because the schema service validates a representation mount's
``purposes`` against it, and a domain may not import another domain's code.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["PURPOSE_TYPE_VALUES", "PurposeType"]


class PurposeType(StrEnum):
    """The first level. A request for one type never matches another."""

    #: The bytes exactly as they arrived. Lineage, not delivery.
    SOURCE = "source"
    #: High-quality derived copies meant for further processing, not viewing.
    #: ``master/audio`` is the one master the platform never makes: an audio
    #: master kept exactly as it was delivered.
    MASTER = "master"
    #: Reduced copies meant to be watched, listened to, edited against, or streamed.
    PROXY = "proxy"
    #: A separated essence track pulled out of a mix. Never the mix itself: the
    #: full-mix listening copy is ``proxy/audio`` and the analysis WAV is
    #: ``analysis/audio``.
    STEM = "stem"
    #: Single images and image sequences derived from time-based essence.
    STILL = "still"
    #: Timed or untimed text derived from the essence.
    TEXT = "text"
    #: Derived inputs shaped for machine analysis: one fixed shape per model family
    #: (16 kHz mono for speech, 48 kHz stereo for audio models), so a model never
    #: reads a lossy container or an arbitrary rate. Distinct from STEM (a track
    #: separated OUT of a mix) and from PROXY (a reduced copy meant for a person):
    #: a downmixed, resampled whole mix is neither. Lossless bytes do not make one
    #: of these a master — it is only as good as the source it was decoded from.
    ANALYSIS = "analysis"


#: The first-level values, for validators that accept plain strings.
PURPOSE_TYPE_VALUES: frozenset[str] = frozenset(member.value for member in PurposeType)
