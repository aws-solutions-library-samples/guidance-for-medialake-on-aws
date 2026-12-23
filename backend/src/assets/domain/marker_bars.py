"""Marker-bar projection — the lane list the player and the metadata tab share.

Pure Python. No AWS imports, no I/O: the caller supplies the alias rows (which
namespaces exist on this asset, at which versions, with what counts) and the
Schema Service namespace records (how each lane is named, grouped, ordered and
coloured). This module decides what a bar IS.

WHY THIS EXISTS AT ALL
----------------------
Both the player and the Segment Metadata tab used to derive lane presentation
CLIENT-side, independently: two copies of a grouping rule, two copies of a
colour fallback, two copies of an alias rule. They were free to disagree about
the same lane, and they did. Deciding it once, here, is the fix.

WHAT IS DELIBERATELY *NOT* HERE
-------------------------------
The level SPLIT. A ``levels`` block can project one namespace into several bars
(a Scenes bar above a Shots bar), but the level value lives inside each row's
``payload``, rows are keyed by ``start_ms``, and no index covers payload fields.
So the server cannot know which level values a version actually contains — nor
how many rows each holds — without a full scan of that version, on every
request, for a lane the caller may not even display.

Splitting on the *declared* values instead would be worse: it would mint a bar
per declared enum value whether or not any row uses it, so a six-value enum
would produce six bars, several empty, and consume most of the client's bar
budget.

So the ``levels`` block is passed through untouched and the split happens on the
client, over rows it has already fetched for a bar it is already showing. The
bar id and visibility key for a split bar come from :func:`bar_id` and
:func:`visibility_key` here, so the two sides cannot invent different keys.

The fix that would move the split server-side is denormalizing per-level counts
at commit time (``commit_segment_version`` already counts rows). Recorded as
debt; it is a write-path change plus a backfill.
"""

from __future__ import annotations

from typing import Any

#: Semantic colour tokens. Mirrors ``frontend/src/config/marker-tokens.ts``.
#:
#: A string vocabulary rather than an int enum so this service can introduce a
#: token without a frontend release: an unrecognised token degrades to
#: ``neutral`` on the client (with a once-only warning) instead of rendering as a
#: number nothing can name.
MARKER_COLOR_TOKENS: frozenset[str] = frozenset(
    {
        "speech",
        "shots",
        "scenes",
        "people",
        "objects",
        "text",
        "audio",
        "annotations",
        "compliance",
        "technical",
        "neutral",
    }
)

#: The token an unknown or absent namespace resolves to.
FALLBACK_MARKER_TOKEN = "neutral"  # lambda-security: not-a-secret (a style token name)

#: The tokens a lane is painted from automatically, in a FIXED order both this service
#: and the client mirror use. Two are left out:
#:
#: * ``neutral`` stays the colour of a lane whose token an older client does not know,
#:   so auto-assigning it would make a real lane look unrecognised;
#: * ``people`` is the per-ENTITY ramp (its hues span hue families, one per person), so
#:   its shades would not read as one family for a kind's producer lanes. A lane that
#:   colours by entity can still declare it.
AUTO_MARKER_TOKENS: tuple[str, ...] = (
    "speech",
    "shots",
    "scenes",
    "objects",
    "text",
    "audio",
    "annotations",
    "compliance",
    "technical",
)


#: Sort key for a lane the namespace record does not order. Ordered lanes come
#: first; a new lane lands at the end of its group rather than reshuffling it.
UNORDERED = 1_000_000


def derive_group(namespace: str) -> str:
    """The dotted prefix a namespace groups under (``audio.transcript`` -> ``audio``).

    Duplicated intentionally from ``segment_service.derive_group`` rather than
    imported: that one is the ALIAS-MAP's fallback and is part of a different
    response contract. Coupling them would mean a change for one silently
    reshaping the other.
    """
    head, _, _ = namespace.partition(".")
    return head or namespace


def lane_kind(namespace: str) -> str:
    """The kind a lane belongs to: its first two dotted segments.

    ``editorial.stories.pegasus`` and ``editorial.stories`` are one kind (a producer
    lane and the lane it produces for); ``audio.transcript`` and
    ``audio.speaker-turns`` are two. A lane's kind decides its colour family, and the
    segments after it decide its shade within the family.
    """
    parts = [part for part in namespace.split(".") if part]
    return ".".join(parts[:2])


def _fnv1a(text: str) -> int:
    """32-bit FNV-1a over UTF-8 — the client mirror computes the same value."""
    value = 0x811C9DC5
    for byte in text.encode("utf-8"):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return value


def marker_token_for_namespace(namespace: str) -> str:
    """The token a namespace prefers, from its kind alone — no name list.

    Every namespace gets a real colour family, including one this service has never
    seen. This is the PREFERENCE; :func:`assign_lane_colours` resolves two kinds
    that prefer the same token on one asset, which a hash cannot avoid on its own.
    """
    kind = lane_kind(namespace)
    if not kind:
        return FALLBACK_MARKER_TOKEN
    return AUTO_MARKER_TOKENS[_fnv1a(kind) % len(AUTO_MARKER_TOKENS)]


def declared_color_token(record: dict[str, Any] | None) -> str | None:
    """A token an operator declared on the namespace record, if it is a real one.

    ``color_token`` is read but does NOT exist on ``NamespaceRecord`` yet. It is
    honoured so the field can be added to the Schema Service later and take effect
    with no change here. An unrecognised value is ignored (automatic assignment
    applies), because a typo should not flatten a lane that can still be placed.
    """
    if record:
        declared = record.get("colorToken") or record.get("color_token")
        if isinstance(declared, str) and declared in MARKER_COLOR_TOKENS:
            return declared
    return None


def resolve_color_token(namespace: str, record: dict[str, Any] | None) -> str:
    """One lane's token without the rest of the asset: declared, else preferred."""
    return declared_color_token(record) or marker_token_for_namespace(namespace)


def assign_lane_colours(
    namespaces: list[str], records: dict[str, dict[str, Any]]
) -> dict[str, tuple[str, int | None]]:
    """``{namespace: (token, hue)}`` for every lane on one asset.

    * **Every lane gets a colour**, from its kind — nothing is keyed on a name list,
      so a new lane (a new producer, a new family) is coloured the day it appears.
    * **A lane that colours by entity** (``colorBy`` on its record) takes ``people``.
    * **Kinds on one asset never share a family** while families remain: a kind
      takes its preferred token (:func:`marker_token_for_namespace`) or, if another
      kind on this asset already holds it, the next free one. Kinds are placed in
      name order, so the outcome is deterministic. A token declared on a record
      wins and is reserved first.
    * **Lanes of one kind share a family and differ in shade**: the kind's own lane
      (or its first) is the family base (hue ``None``); the others take hues 1, 2,
      ... in name order, so Story, Story (Pegasus) and Story (Transcript) read as
      one kind in distinguishable shades.
    """
    by_kind: dict[str, list[str]] = {}
    for namespace in sorted(set(namespaces)):
        by_kind.setdefault(lane_kind(namespace), []).append(namespace)

    kind_token: dict[str, str] = {}
    # Declared tokens first: an operator's choice is not displaced by a hash. A lane
    # that colours each row by ENTITY (its record declares `colorBy`) takes the
    # `people` ramp, which is built to tell many entities apart — a property of the
    # lane's data, not of its name.
    for kind, members in by_kind.items():
        declared = next(
            (t for t in (declared_color_token(records.get(ns)) for ns in members) if t), None
        )
        if not declared and any(
            str((records.get(ns) or {}).get("colorBy") or "").strip() for ns in members
        ):
            declared = "people"
        if declared:
            kind_token[kind] = declared
    used = set(kind_token.values())
    for kind in sorted(by_kind):
        if kind in kind_token:
            continue
        preferred = AUTO_MARKER_TOKENS.index(marker_token_for_namespace(kind))
        for step in range(len(AUTO_MARKER_TOKENS)):
            token = AUTO_MARKER_TOKENS[(preferred + step) % len(AUTO_MARKER_TOKENS)]
            if token not in used:
                break
        else:  # more kinds than families: share the preferred one
            token = AUTO_MARKER_TOKENS[preferred]
        kind_token[kind] = token
        used.add(token)

    out: dict[str, tuple[str, int | None]] = {}
    for kind, members in by_kind.items():
        base = kind if kind in members else members[0]
        others = [ns for ns in members if ns != base]
        out[base] = (kind_token[kind], None)
        for index, namespace in enumerate(others, start=1):
            out[namespace] = (kind_token[kind], index)
    return out


def resolve_color_override(record: dict[str, Any] | None) -> str | None:
    """A lane's explicit CSS colour, when an operator has declared one.

    Read speculatively, exactly like ``color_token`` above: ``colorOverride``
    does not exist on ``NamespaceRecord`` yet, and is honoured here so the field
    can be added later with no change on this side.

    WHY THIS IS NOT THE RECORD'S ``color`` FIELD
    --------------------------------------------
    It used to be, and that was a defect. ``color`` is half of the record's
    ``(icon, color)`` BADGING pair — the seeder writes ``icon="audio-lines",
    color="sky"`` together, and the extension templates pair ``icon="film"`` with
    ``color="violet"`` the same way. Those are design-palette NAMES, which is a
    perfectly good vocabulary for a chip or an icon tint but is not a CSS colour:
    ``background-color: sky`` paints nothing. Piping it here sent every seeded
    lane an override the client had to reject on arrival, logging a warning twice
    per page load and painting from the token anyway.

    So the field was never the lane's canvas colour, and three properties of the
    real one show why it cannot become it by adding a name lookup:

    * marker colours are authored per light/dark mode and MEASURED against the
      marker-bar surface (see ``marker-tokens.ts``: >=15 dE between tokens, >=3:1
      contrast). One mode-blind palette name clears neither gate.
    * an override wins outright over ``colorHue``, so a lane that paints per
      ENTITY — a Faces lane giving each person their own hue — would collapse to
      one flat colour the moment its badge name became paintable.
    * the token already distinguishes these lanes, and does it better:
      :func:`assign_lane_colours` gives every kind on an asset its own family.

    Dropping the mapping is therefore a visual no-op — the client already
    resolved these lanes from their token, because it rejected the name — and it
    leaves ``colorOverride`` meaning only what it says: a colour to paint.
    """
    if not record:
        return None
    declared = record.get("colorOverride") or record.get("color_override")
    if isinstance(declared, str) and declared.strip():
        return declared.strip()
    return None


def visibility_key(namespace: str, level: str | None = None) -> str:
    """The SHARED 👁 key for a lane, or for one level of a split lane.

    One key space for the tab and the player. Alias-free on purpose: production
    and candidate are the same lane in two states and share a toggle, and the
    alias axis is carried separately by the client's candidate opt-in.
    """
    return f"{namespace}:{level}" if level else namespace


def bar_id(namespace: str, alias: str, level: str | None = None) -> str:
    """A bar's stable identity.

    Derived, not stored: no table, and no question about what happens to the id
    when a level value is renamed. Deterministic across requests so the client's
    registry can diff two projections.

    OPAQUE to the client — every part of it is also exposed as its own field, so
    nothing needs to parse this, and the derivation can change without breaking a
    deployed client.
    """
    return f"{namespace}:{alias}:{level}" if level else f"{namespace}:{alias}"


def lane_fallback_label(namespace: str) -> str:
    """Humanize a namespace when no record supplies a display name.

    ``audio.speaker-turns`` -> ``Speaker turns``. The group prefix is dropped
    because the response already groups by it, so repeating it in the label just
    makes every lane in a group start with the same word.
    """
    parts = [part for part in namespace.split(".") if part]
    tail = parts[1:] if len(parts) > 1 else parts
    label = " ".join(tail).replace("-", " ").replace("_", " ").strip()
    if not label:
        return namespace
    return label[0].upper() + label[1:]


def _alias_states(alias_row: dict[str, Any]) -> list[tuple[str, int, int]]:
    """The (alias, version, count) pairs this lane actually has committed.

    Both aliases are emitted when both exist, so the client can offer a
    production/candidate comparison. A candidate pointing at the SAME version as
    production is NOT emitted: the two resolve to identical rows, so a second bar
    would duplicate the first and its toggle would appear broken.
    """
    production = alias_row.get("production")
    candidate = alias_row.get("candidate")
    states: list[tuple[str, int, int]] = []
    if production is not None:
        states.append(("production", int(production), int(alias_row.get("production_count") or 0)))
    if candidate is not None and candidate != production:
        states.append(("candidate", int(candidate), int(alias_row.get("candidate_count") or 0)))
    return states


def project_marker_bars(
    alias_rows: list[dict[str, Any]],
    records: dict[str, dict[str, Any]] | None = None,
    *,
    editable_fields: dict[str, list[str]] | None = None,
    editability: dict[str, dict[str, Any]] | None = None,
    edit_endpoint: str | None = None,
) -> list[dict[str, Any]]:
    """Project alias rows + namespace records into the marker-bar list.

    One bar per (namespace, committed alias). Ordering is decided here, once, so
    the player's mount budget and the tab's lane order agree by construction:
    by ``(group_order, group, order, namespace, alias)``, with production before
    its candidate sibling.

    EDITABILITY
    -----------
    Editability is a PER-FIELD flag inside the compiled schema artifact, so this
    function cannot derive it — resolving an artifact is I/O and this module is
    pure. The caller resolves it and passes ``editable_fields`` (namespace ->
    editable field names) and ``edit_endpoint`` (one path for the whole asset;
    every lane writes through the same route).

    A bar is ``editable`` only when its namespace has at least one editable field
    AND an endpoint was supplied. The caller is expected to supply the endpoint
    only when the CALLER may write — an affordance that 403s is worse than no
    affordance.

    BOTH aliases carry it. The base of an edit is the alias being edited: editing
    the production bar bases on production, editing a visible candidate bases on
    that candidate and stays there. That settles which alias an edit bases on, and it
    is why the candidate bar is no longer excluded.

    ``outstandingCandidate`` is the warning half. A production save COMMITS
    ``REMOVE candidate`` (see ``commit_segment_version``), so publishing an edit
    discards whatever candidate the lane was holding — a reviewer's draft, or a
    pipeline re-run waiting to be promoted. The production bar therefore names the
    candidate it would displace, with its version and row count, so the UI can warn
    with real numbers. It is ``None`` when there is nothing to lose. Decided here
    rather than left to the client, which would otherwise have to correlate two
    bars and re-derive the same fact.

    This previously hardcoded ``editable=False`` for every bar, justified by "every
    seeded segment field carries ``editable=False`` (systemDefined forces it)".
    That claim was **false**: all three seeded segment namespaces
    (``audio.transcript``, ``appearances.faces``, ``audio.speaker-turns``) carry
    ``label`` and ``notes`` as ``editable=True, systemDefined=False`` — verified
    against a deployed Schema Service. Only the time range and the
    machine-produced fields (confidence, speaker, personId, sentiment,
    nameSource, language, translated) are system-defined. The claim mattered
    because it read as "there is nothing to edit yet", which is the reason a
    reader would not start editing.
    """
    records = records or {}
    editable_fields = editable_fields or {}
    editability = editability or {}
    bars: list[dict[str, Any]] = []
    colours = assign_lane_colours(
        [row.get("namespace") or "" for row in alias_rows if row.get("namespace")], records
    )

    for alias_row in alias_rows:
        namespace = alias_row.get("namespace") or ""
        if not namespace:
            continue
        record = records.get(namespace)
        group = (record or {}).get("group") or derive_group(namespace)
        group_order = _as_int((record or {}).get("groupOrder"), UNORDERED)
        order = _as_int((record or {}).get("order"), UNORDERED)
        label = ((record or {}).get("displayName") or "").strip() or lane_fallback_label(namespace)
        token, hue = colours[namespace]
        # NOT the record's `color` — that is the (icon, color) badging pair, and a
        # palette name cannot be painted. See `resolve_color_override`.
        override = resolve_color_override(record)
        levels = (record or {}).get("levels") or None
        # Which payload field identifies the ENTITY a row is about.
        # Passed through for exactly the reason `levels` is: the value lives inside
        # each row's payload, no index covers payload fields, and the client is
        # already holding the rows. Blank strings normalise to None so a record with
        # an empty field does not make every row look entity-coloured.
        color_by = ((record or {}).get("colorBy") or "").strip() or None

        states = _alias_states(alias_row)
        # What a production save would displace. Only meaningful ON the production
        # bar, and only when the candidate is a DIFFERENT version — a candidate
        # pointing at production is not an outstanding draft.
        outstanding = next(
            (
                {"version": version, "markerCount": count}
                for alias, version, count in states
                if alias == "candidate"
            ),
            None,
        )

        for alias, version, count in states:
            reasoned = editability.get(namespace)
            if reasoned is None:
                compatibility_fields = sorted(editable_fields.get(namespace) or ())
                reasoned = {
                    "state": "editable" if compatibility_fields else "schema_unavailable",
                    "reason": None if compatibility_fields else "schema_descriptor_unavailable",
                    "fields": [
                        {
                            "name": name,
                            "displayName": name,
                            "type": "string",
                            "required": False,
                            "multiline": False,
                            "constraints": {},
                            "supported": True,
                            "readOnly": False,
                        }
                        for name in compatibility_fields
                    ],
                }
            descriptors = list(reasoned.get("fields") or [])
            fields = sorted(
                field["name"]
                for field in descriptors
                if isinstance(field, dict)
                and field.get("supported") is not False
                and isinstance(field.get("name"), str)
            )
            can_edit = reasoned.get("state") == "editable" and bool(fields) and bool(edit_endpoint)
            public_editability = {
                "state": "editable" if can_edit else reasoned.get("state", "schema_unavailable"),
                "reason": None if can_edit else reasoned.get("reason"),
                "endpoint": edit_endpoint if can_edit else None,
                "fields": descriptors,
            }
            write_mode = reasoned.get("write_mode")
            if write_mode in {"direct", "gated", "review"}:
                public_editability["writeMode"] = write_mode
            bars.append(
                {
                    "id": bar_id(namespace, alias),
                    "namespace": namespace,
                    "alias": alias,
                    "visibilityKey": visibility_key(namespace),
                    "label": label,
                    "group": group,
                    "order": order,
                    "version": version,
                    "colorToken": token,
                    "colorHue": hue,
                    "colorOverride": override,
                    "markerCount": count,
                    # The client splits and counts undeclared values over rows it
                    # has already fetched (see the module docstring). Passed
                    # through so it applies the declaration rather than guessing.
                    "levels": levels,
                    # The payload field naming the entity a row is about. The
                    # client hashes that value into the token's hue ramp, so the
                    # same person reads the same colour everywhere with nothing
                    # stored per marker.
                    "colorBy": color_by,
                    "editable": can_edit,
                    "editEndpoint": edit_endpoint if can_edit else None,
                    # WHICH fields the editor may offer. Without this the client
                    # would either guess or make its own Schema call, and the two
                    # answers could disagree about the same lane.
                    "editableFields": fields,
                    "editability": public_editability,
                    # The draft a production save would discard. Never set on the
                    # candidate bar — you cannot displace yourself.
                    "outstandingCandidate": outstanding if alias == "production" else None,
                    "defaultVisible": alias == "production",
                    "_sort": (group_order, group, order, namespace, alias != "production"),
                }
            )

    bars.sort(key=lambda bar: bar.pop("_sort"))
    return bars


def _as_int(value: Any, default: int) -> int:
    """Coerce a record field to int, tolerating DynamoDB ``Decimal`` and junk.

    Namespace records round-trip through DynamoDB, so numeric fields arrive as
    ``Decimal``; and ``order``/``groupOrder`` are operator-authored, so a string
    or ``None`` is a realistic input rather than a defensive hypothetical. A
    bad value must not break the whole lane list.
    """
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
