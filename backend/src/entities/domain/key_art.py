"""The key-art slot's one non-URL value: "render the map of this entity's own place".

An entity's key-art field (the Presentation Block's ``thumbnail_field``) holds an
image path — the ``/media/thumb/*`` path the "Change key art" picker writes. The art
precedence is key art → primary asset → (client-side) map → monogram, so a located
entity with ANY linked asset shows that asset, and the map only ever replaces the
monogram. A curator who wants the map for a location that also has photos had no
lever: clearing key art falls to the primary asset, and un-starring the primary is
not an option (the automatic lifecycle promotes the next link).

:data:`MAP_KEY_ART` is that lever. Stored in the same field, through the same governed
metadata write, under the same grant — so nothing about WHO may change key art moves.
The read-time resolver treats it as a key-art HIT (it still short-circuits the
primary-asset arm, which is the point) that resolves to NO thumbnail, so every
consumer that renders ``thumbnail`` sees ``None`` rather than a string it would hand to
an ``<img>``. The client recognises the same value where it walks the binding itself
and draws its static map instead — see ``frontend/src/features/entities/model/keyArt.ts``,
which is the other half of this contract and must spell the value identically.

A sentinel in the existing string field rather than a new ``art_source`` attribute
because the field already IS the curator's choice — one slot, one write path, one
grant — and because the star-always-wins rule (``useSetPrimaryAsset`` clears key art
when a primary is chosen) then covers "go back to an associated asset" with no new code.

Location key art
"""

from __future__ import annotations

__all__ = ["MAP_KEY_ART", "is_map_key_art"]

#: The key-art value meaning "the static map of this entity's own coordinates".
#: Deliberately not a path and not a URL scheme a browser would fetch.
MAP_KEY_ART = "map:coordinates"


def is_map_key_art(value: object) -> bool:
    """Whether a resolved key-art value is the map choice rather than an image path."""
    return isinstance(value, str) and value.strip() == MAP_KEY_ART
