"""Recognising a cataloguer's statement that a record depicts THIS person.

Library catalogues name a subject with an authority heading — ``Douglass,
Frederick,--1818-1895`` — carrying the life years that distinguish one Frederick
Douglass from another. When a record's subject heading names the person with the
right life years, a cataloguer has asserted who is depicted, which is stronger
evidence than any title. Smithsonian National Portrait Gallery records do the same
with an explicit ``Sitter`` role: ``Frederick Douglass, Feb 1818 - 20 Feb 1895``.

Two things make a heading NOT a depiction, both measured on live LOC data:

* a **subdivision**: ``Douglass, Frederick,--1818-1895--Quotations`` is a poster of
  his words; ``--Homes & haunts`` is his house; ``--Public appearances`` is a crowd
  at an event. Only a bare heading, or ``--Portraits``, is taken as a portrait;
* **different years**: a heading for another person of the same name.

"""

from __future__ import annotations

import re

from identity import name_token_set
from matching import Subject

__all__ = ["heading_matches", "sitter_matches"]

#: Subdivisions that still describe a portrait of the person.
_PORTRAIT_SUBDIVISIONS = frozenset({"portraits", "portrait", "photographs", "pictorial works"})

_LIFE_YEARS = re.compile(r"(\d{4})\s*-\s*(\d{4})?")


def _years_agree(years: tuple[int | None, int | None], subject: Subject) -> bool:
    """Life years stated in a heading must agree with the subject's.

    Years are REQUIRED. A heading without them could be any namesake, and the whole
    value of an authority heading is that it disambiguates.
    """
    born, died = years
    if born is None:
        return False
    if subject.birth_year is None or born != subject.birth_year:
        return False
    return died is None or subject.death_year is None or died == subject.death_year


def heading_matches(subject: Subject, heading: str) -> bool:
    """Whether a catalogue subject heading names ``subject`` as the depicted person."""
    if not heading:
        return False
    segments = [s.strip() for s in heading.split("--")]
    name_part = segments[0]
    years: tuple[int | None, int | None] = (None, None)
    match = _LIFE_YEARS.search(name_part)
    if match:
        years = (int(match.group(1)), int(match.group(2)) if match.group(2) else None)
        name_part = name_part[: match.start()]
    for segment in segments[1:]:
        found = _LIFE_YEARS.fullmatch(segment.strip(" .,"))
        if found and years == (None, None):
            years = (int(found.group(1)), int(found.group(2)) if found.group(2) else None)
            continue
        if segment.casefold().strip(" .") in _PORTRAIT_SUBDIVISIONS:
            continue
        # Any other subdivision — Quotations, Homes & haunts, Public appearances,
        # Monuments, Death and burial — is ABOUT the person, not a picture of them.
        return False

    # "Douglass, Frederick," → "Frederick Douglass"
    surname, _, forenames = name_part.strip(" ,.").partition(",")
    natural = f"{forenames.strip()} {surname.strip()}".strip()
    heading_tokens = name_token_set(natural)
    if not heading_tokens:
        return False
    # EQUAL token sets, not a subset: "Douglass, Frederick" must not match a heading
    # that names somebody with an extra given name.
    if not any(name_token_set(n) == heading_tokens for n in subject.names):
        return False
    return _years_agree(years, subject)


_SITTER_YEARS = re.compile(r"(\d{4})\D+(\d{4})?")


def sitter_matches(subject: Subject, sitter: str) -> bool:
    """Whether a Smithsonian ``Sitter`` value names ``subject``.

    The value is ``"Frederick Douglass, Feb 1818 - 20 Feb 1895"``: a natural-order
    name, then life dates of varying precision. Same rule as a heading — equal name
    tokens and agreeing years.
    """
    if not sitter:
        return False
    name_part, _, dates = sitter.partition(",")
    heading_tokens = name_token_set(name_part)
    if not heading_tokens or not any(name_token_set(n) == heading_tokens for n in subject.names):
        return False
    years = re.findall(r"(?<!\d)(\d{4})(?!\d)", dates)
    born = int(years[0]) if years else None
    died = int(years[1]) if len(years) > 1 else None
    return _years_agree((born, died), subject)
