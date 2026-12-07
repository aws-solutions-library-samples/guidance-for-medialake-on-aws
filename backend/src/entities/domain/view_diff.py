"""View-definition diff, in editor vocabulary. Pure.

An admin comparing their customised view against a newer release is not reading a
data structure — they are asking "what would change in my editor if I took this?".
So the output is a list of entries an editor can name and address: a SECTION was
added, a BINDING moved, an OPTION now has a different value, and beside each, what
*yours* currently says. Never a JSON blob, and never a line-based text diff: both
force the reader to re-derive the editor's own vocabulary from punctuation.

## The four rules that make the output readable

1. **Sections match by ``id``, not position.** A release that reorders two
   sections has changed nothing an author cares about; a positional diff reports
   every field of both as changed. Positional matching is kept only as the
   fallback for sections that carry no id, where there is nothing better.

2. **A whole-section difference is ONE entry.** A release adding a 12-field
   section produces one ``+ SECTION``, not twelve ``+ OPTION`` rows the reader has
   to recognise as a single act. Section-level add/remove is settled first, and
   only sections present on both sides are walked inside.

3. **Bindings are diffed as an ordered set, per field.** They are the one list an
   author reasons about element-by-element, so an added field is its own entry
   rather than a changed-list value. A pure reorder is a single ``~ BINDING``
   entry on ``bindings`` — meaningful (display order) but not four separate
   changes.

4. **Every other leaf is an OPTION with a scalar value.** Nested objects are
   walked to their leaves rather than summarised, because "3 settings differ" is
   not something an author can act on. A list of scalars is itself a leaf: its
   order is part of its meaning.

## What a value is allowed to look like

:func:`render_value` returns a short display string or ``None`` for *absent on
this side*. Absent and ``null`` are different answers and are rendered
differently — a diff that showed both as blank would make "this option was
removed" indistinguishable from "this option was set to nothing".

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "CHANGE_ADDED",
    "CHANGE_CHANGED",
    "CHANGE_REMOVED",
    "CHANGE_VOCABULARY",
    "KIND_BINDING",
    "KIND_OPTION",
    "KIND_SECTION",
    "MAX_RENDERED_LENGTH",
    "DiffEntry",
    "ViewDiff",
    "diff_definitions",
    "render_value",
]

# ---------------------------------------------------------------------------
# The two closed vocabularies the renderer switches on
# ---------------------------------------------------------------------------

#: A whole section. Rendered ``+ SECTION`` / ``- SECTION``.
KIND_SECTION = "section"
#: One field reference inside a section's ``bindings``, or their order.
KIND_BINDING = "binding"
#: Any other leaf setting, inside a section or at the document root.
KIND_OPTION = "option"

#: Present upstream, absent in the tenant's copy — what taking the update adds.
CHANGE_ADDED = "added"
#: Present in the tenant's copy, absent upstream — what taking the update would
#: REMOVE. Named from the tenant's point of view because that is who reads it, and
#: it is the half of a diff that costs them something.
CHANGE_REMOVED = "removed"
#: Present on both sides with different values.
CHANGE_CHANGED = "changed"

CHANGE_VOCABULARY = (CHANGE_ADDED, CHANGE_REMOVED, CHANGE_CHANGED)

#: Rendered values are display strings, not payloads. Past this length a value
#: stops informing and starts crowding out the entries around it.
MAX_RENDERED_LENGTH = 200

#: Document keys that are structure rather than settings, handled by their own
#: rules and never leaf-diffed at the root.
_STRUCTURAL_KEYS = ("sections",)

#: The section key whose list is diffed element-wise (rule 3).
_BINDINGS_KEY = "bindings"


# ---------------------------------------------------------------------------
# Value rendering
# ---------------------------------------------------------------------------


def render_value(value: Any) -> str:
    """Render one leaf value as a short display string.

    ``None`` renders as the literal ``"null"`` rather than an empty string: a set
    option and a removed option must not look the same.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        # Before the int check — bool is an int in Python, and "True" is the
        # spelling an author recognises from nothing.
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _truncate(value)
    if isinstance(value, (list, tuple)):
        return _truncate(", ".join(render_value(item) for item in value))
    # A dict reaching here is a leaf only because it is empty; anything else was
    # walked. Rendered as its key count rather than its content, which is the one
    # honest thing to say about a structure nobody decomposed.
    if isinstance(value, dict):
        return "{}" if not value else f"{{{len(value)} keys}}"
    return _truncate(str(value))


def _truncate(text: str) -> str:
    if len(text) <= MAX_RENDERED_LENGTH:
        return text
    return text[: MAX_RENDERED_LENGTH - 1] + "…"


# ---------------------------------------------------------------------------
# The entries
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DiffEntry:
    """One difference, addressed the way the editor addresses it.

    ``theirs``/``mine`` are the two halves the surface renders as the upstream
    line and the YOURS line. Exactly one is ``None`` for an add or a remove; both
    are set for a change.
    """

    kind: str
    change: str
    #: Dotted path into the definition, matching the convention structural
    #: validation already uses (``sections.2.component``) so the editor can mark
    #: the same control from either source.
    path: str
    #: What the editor calls this thing — a section title, a field reference, an
    #: option's own key. Never a path; the path is separate for a reason.
    label: str
    #: The section this belongs to, by id (or index when the section has no id).
    #: Empty for a document-root option.
    section: str = ""
    theirs: str | None = None
    mine: str | None = None

    def to_dict(self) -> dict[str, str]:
        data = {
            "kind": self.kind,
            "change": self.change,
            "path": self.path,
            "label": self.label,
        }
        if self.section:
            data["section"] = self.section
        # Absent-not-null: the renderer decides whether to draw a YOURS row from
        # the key's presence, so a null would draw an empty row for an addition.
        if self.theirs is not None:
            data["theirs"] = self.theirs
        if self.mine is not None:
            data["mine"] = self.mine
        return data


@dataclass(frozen=True)
class ViewDiff:
    """The whole comparison. Empty ``entries`` means the two documents agree."""

    entries: tuple[DiffEntry, ...]

    @property
    def is_empty(self) -> bool:
        return not self.entries

    @property
    def counts(self) -> dict[str, int]:
        """Per-change totals, so the surface can summarise without re-walking.

        Every vocabulary member is present with a zero rather than omitted: a
        caller reading ``counts["removed"]`` must not have to guard for absence to
        find out that nothing would be removed.
        """
        totals = dict.fromkeys(CHANGE_VOCABULARY, 0)
        for entry in self.entries:
            totals[entry.change] += 1
        return totals

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": [entry.to_dict() for entry in self.entries],
            "counts": self.counts,
        }


# ---------------------------------------------------------------------------
# The diff
# ---------------------------------------------------------------------------


def diff_definitions(mine: Any, theirs: Any) -> ViewDiff:
    """Compare the tenant's definition against an upstream release body.

    Argument order is the reader's order: ``mine`` is what is running now,
    ``theirs`` is what taking the update would install. A non-dict on either side
    yields an empty diff rather than raising — an unreadable release body is the
    gateway's failure to report, and a differ that raised would turn a soft
    "currency unavailable" into a broken panel.
    """
    if not isinstance(mine, dict) or not isinstance(theirs, dict):
        return ViewDiff(entries=())

    entries: list[DiffEntry] = []
    entries.extend(_diff_sections(mine, theirs))
    entries.extend(_diff_root_options(mine, theirs))
    # Sorted so two runs over the same pair of documents produce the same order,
    # and so the editor's own top-to-bottom reading is preserved within a section.
    entries.sort(key=lambda entry: (entry.section, _KIND_ORDER[entry.kind], entry.path))
    return ViewDiff(entries=tuple(entries))


#: Within a section: the section entry itself, then bindings, then options — the
#: order an author edits them in.
_KIND_ORDER = {KIND_SECTION: 0, KIND_BINDING: 1, KIND_OPTION: 2}


def _section_key(section: Any, index: int) -> str:
    """The identity a section is matched by: its ``id``, else its position.

    A positional key is prefixed so it can never collide with an authored id, and
    so a reader of the path can tell which kind of match produced it.
    """
    if isinstance(section, dict):
        section_id = section.get("id")
        if isinstance(section_id, str) and section_id:
            return section_id
    return f"#{index}"


def _sections_by_key(definition: dict[str, Any]) -> dict[str, tuple[int, dict[str, Any]]]:
    raw = definition.get("sections")
    if not isinstance(raw, list):
        return {}
    result: dict[str, tuple[int, dict[str, Any]]] = {}
    for index, section in enumerate(raw):
        if isinstance(section, dict):
            result[_section_key(section, index)] = (index, section)
    return result


def _section_label(section: dict[str, Any], key: str) -> str:
    """What to call a section: its authored title, else its component, else its key."""
    for candidate in (section.get("title"), section.get("label"), section.get("component")):
        if isinstance(candidate, str) and candidate:
            return candidate
    return key


def _diff_sections(mine: dict[str, Any], theirs: dict[str, Any]) -> list[DiffEntry]:
    """Rule 1 + rule 2: match by id, and settle whole-section differences first."""
    mine_sections = _sections_by_key(mine)
    theirs_sections = _sections_by_key(theirs)
    entries: list[DiffEntry] = []

    for key, (index, section) in theirs_sections.items():
        if key not in mine_sections:
            entries.append(
                DiffEntry(
                    kind=KIND_SECTION,
                    change=CHANGE_ADDED,
                    path=f"sections.{index}",
                    label=_section_label(section, key),
                    section=key,
                    theirs=_section_summary(section),
                )
            )

    for key, (index, section) in mine_sections.items():
        if key not in theirs_sections:
            entries.append(
                DiffEntry(
                    kind=KIND_SECTION,
                    change=CHANGE_REMOVED,
                    path=f"sections.{index}",
                    label=_section_label(section, key),
                    section=key,
                    mine=_section_summary(section),
                )
            )

    for key, (mine_index, mine_section) in mine_sections.items():
        if key not in theirs_sections:
            continue
        _, theirs_section = theirs_sections[key]
        # The path uses the tenant's index: the reader is looking at their own
        # editor, and an upstream index would address a control they do not have.
        prefix = f"sections.{mine_index}"
        entries.extend(_diff_bindings(mine_section, theirs_section, prefix=prefix, section=key))
        entries.extend(
            _diff_section_options(mine_section, theirs_section, prefix=prefix, section=key)
        )
    return entries


def _section_summary(section: dict[str, Any]) -> str:
    """A one-line stand-in for a section that exists on only one side.

    Its component and binding count, because that is what distinguishes two
    sections at a glance — not a serialisation of everything inside it, which is
    the raw-JSON output this module exists to avoid.
    """
    component = section.get("component")
    bindings = section.get(_BINDINGS_KEY)
    count = len(bindings) if isinstance(bindings, list) else 0
    parts = []
    if isinstance(component, str) and component:
        parts.append(component)
    parts.append(f"{count} binding{'s' if count != 1 else ''}")
    return " · ".join(parts)


def _binding_list(section: dict[str, Any]) -> list[str]:
    raw = section.get(_BINDINGS_KEY)
    if not isinstance(raw, list):
        return []
    return [item if isinstance(item, str) else render_value(item) for item in raw]


def _diff_bindings(
    mine_section: dict[str, Any],
    theirs_section: dict[str, Any],
    *,
    prefix: str,
    section: str,
) -> list[DiffEntry]:
    """Rule 3: per-field adds and removes, plus one entry for a pure reorder."""
    mine_bindings = _binding_list(mine_section)
    theirs_bindings = _binding_list(theirs_section)
    if mine_bindings == theirs_bindings:
        return []

    entries: list[DiffEntry] = []
    mine_set, theirs_set = set(mine_bindings), set(theirs_bindings)
    # Enumerated rather than `.index(field)`: a section that binds the same field twice
    # (legal — the schema does not forbid it) made `.index` return the FIRST position for
    # every occurrence, so two identical entries landed at the same path. It is also the
    # difference between one pass and a quadratic one.
    for index, field in enumerate(theirs_bindings):
        if field not in mine_set:
            entries.append(
                DiffEntry(
                    kind=KIND_BINDING,
                    change=CHANGE_ADDED,
                    path=f"{prefix}.{_BINDINGS_KEY}.{index}",
                    label=field,
                    section=section,
                    theirs=field,
                )
            )
    for index, field in enumerate(mine_bindings):
        if field not in theirs_set:
            entries.append(
                DiffEntry(
                    kind=KIND_BINDING,
                    change=CHANGE_REMOVED,
                    path=f"{prefix}.{_BINDINGS_KEY}.{index}",
                    label=field,
                    section=section,
                    mine=field,
                )
            )
    if mine_set == theirs_set:
        # Same fields, different order. One entry: the author changed one thing
        # (display order), and reporting it as N moves would misdescribe the act.
        entries.append(
            DiffEntry(
                kind=KIND_BINDING,
                change=CHANGE_CHANGED,
                path=f"{prefix}.{_BINDINGS_KEY}",
                label=_BINDINGS_KEY,
                section=section,
                theirs=render_value(theirs_bindings),
                mine=render_value(mine_bindings),
            )
        )
    return entries


def _diff_section_options(
    mine_section: dict[str, Any],
    theirs_section: dict[str, Any],
    *,
    prefix: str,
    section: str,
) -> list[DiffEntry]:
    """Rule 4, inside a section. ``bindings`` is excluded — rule 3 owns it."""
    return _diff_leaves(
        _flatten(mine_section, skip=(_BINDINGS_KEY,)),
        _flatten(theirs_section, skip=(_BINDINGS_KEY,)),
        path_prefix=f"{prefix}.",
        section=section,
    )


def _diff_root_options(mine: dict[str, Any], theirs: dict[str, Any]) -> list[DiffEntry]:
    """Rule 4, at the document root — ``schemaVersion``, ``groups``, ``actions``…

    ``sections`` is excluded because rules 1-3 own it. Everything else is walked
    to leaves, including the object lists (``groups``, ``actions``), which are
    matched by their own ``id`` for the same reason sections are.
    """
    return _diff_leaves(
        _flatten(mine, skip=_STRUCTURAL_KEYS),
        _flatten(theirs, skip=_STRUCTURAL_KEYS),
        path_prefix="",
        section="",
    )


def _diff_leaves(
    mine_leaves: dict[str, Any],
    theirs_leaves: dict[str, Any],
    *,
    path_prefix: str,
    section: str,
) -> list[DiffEntry]:
    entries: list[DiffEntry] = []
    for path in sorted(set(mine_leaves) | set(theirs_leaves)):
        in_mine, in_theirs = path in mine_leaves, path in theirs_leaves
        mine_value = mine_leaves.get(path)
        theirs_value = theirs_leaves.get(path)
        if in_mine and in_theirs:
            if mine_value == theirs_value:
                continue
            change, rendered = (
                CHANGE_CHANGED,
                (render_value(theirs_value), render_value(mine_value)),
            )
        elif in_theirs:
            change, rendered = CHANGE_ADDED, (render_value(theirs_value), None)
        else:
            change, rendered = CHANGE_REMOVED, (None, render_value(mine_value))
        entries.append(
            DiffEntry(
                kind=KIND_OPTION,
                change=change,
                path=f"{path_prefix}{path}",
                # The leaf's own key, not the whole dotted path: the path already
                # says where it is, and the label is what the control is called.
                label=path.rsplit(".", 1)[-1],
                section=section,
                theirs=rendered[0],
                mine=rendered[1],
            )
        )
    return entries


def _flatten(
    value: Any,
    *,
    skip: tuple[str, ...] = (),
    prefix: str = "",
) -> dict[str, Any]:
    """Walk a document to its leaves, keyed by dotted path.

    A leaf is a scalar, a list of scalars, or an empty container. Object lists are
    keyed by each element's ``id`` when it has one — so a reordered ``actions``
    list is not reported as every action changing — and by index when it does not.
    """
    leaves: dict[str, Any] = {}
    if not isinstance(value, dict):
        return leaves
    for key, item in value.items():
        if prefix == "" and key in skip:
            continue
        path = f"{prefix}{key}"
        if isinstance(item, dict) and item:
            leaves.update(_flatten(item, prefix=f"{path}."))
        elif isinstance(item, list) and any(isinstance(element, dict) for element in item):
            for index, element in enumerate(item):
                element_key = _section_key(element, index)
                if isinstance(element, dict) and element:
                    leaves.update(_flatten(element, prefix=f"{path}.{element_key}."))
                else:
                    leaves[f"{path}.{element_key}"] = element
        else:
            leaves[path] = item
    return leaves
