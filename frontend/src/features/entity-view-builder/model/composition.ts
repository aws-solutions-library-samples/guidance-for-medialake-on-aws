/**
 * Every composition edit, as a pure function from a definition body to a new one.
 *
 * ## Why pure, and why here
 *
 * The canvas, the keyboard controls, the inspector and the drag handler all perform
 * the SAME edits by different gestures. Putting the edits in the store's actions would
 * make each gesture's behaviour observable only by rendering it, and jsdom cannot
 * perform a pointer drag — so the drop path in particular would be untestable in the
 * only way that matters. As functions over a document they are table-testable, and the
 * store becomes a thin holder of the current body.
 *
 * Every function returns a NEW body and never mutates its argument. Sections and
 * groups are replaced rather than edited in place, so a caller comparing identities
 * (React, the dirty flag) sees the change.
 *
 * ## The one invariant these functions must not break
 *
 * **All-or-nothing grouping.** The server refuses a definition that mixes grouped and
 * groupless content sections (`ENTITYVIEW-013`, "this view groups its sections, so
 * every content section must name a group"). So:
 *
 * - {@link addSection} places a new section in a group whenever the view HAS groups —
 *   inheriting the group of whatever it was dropped beside, falling back to the first;
 * - {@link createGroup} moves every existing groupless content section into the first
 *   group it creates, which is why the first `＋ New group` creates TWO groups
 *   ("Overview" for what is already there, plus the empty one the author asked for);
 * - {@link deleteGroup} merges its members into the previous group rather than
 *   orphaning them, which would produce exactly the refused mixture.
 *
 * A rail section is outside the question entirely — the rule is about content
 * sections, and `layout.ts` partitions rail placements out before grouping matters.
 */

import type {
  ViewActionSlot,
  ViewArrangement,
  ViewComponentKey,
  ViewDefinitionBody,
  ViewGraphConfig,
  ViewGroup,
  ViewGroupPlacement,
  ViewHeader,
  ViewColumns,
  ViewMapSize,
  ViewRelationshipProfile,
  ViewSectionDefinition,
  ViewSectionStyle,
  ViewSpan,
  ViewZone,
} from '@/features/entities/view-renderer';
import {
  effectiveZone,
  groupOf,
  isRailPlacement,
  resolveArrangement,
  resolveRegionColumns,
  spanOf,
  zoneOf,
} from '@/features/entities/view-renderer';

/** The four aspect presets the contract offers, shared by the header and asset sections. */
export type ViewAspect = NonNullable<ViewSectionStyle['aspect']>;

/** A removed section and where it was, so a delete can be undone exactly. */
export interface RemovedSection {
  section: ViewSectionDefinition;
  index: number;
  /**
   * The action slots this section owned, with the positions they held.
   *
   * They travel with the removal because an orphaned slot is a BLOCKING finding: deleting
   * a section that owns one would otherwise leave a document that cannot be saved.
   */
  actions?: { slot: ViewActionSlot; position: number }[];
}

/** The id every first-group migration parks existing content in. */
export const OVERVIEW_GROUP_ID = 'overview';

// Ids

/**
 * A readable, deterministic, unique section id.
 *
 * Derived from the component rather than random: an id appears in drift findings, in
 * error `field` paths (`sections.2.bindings`) and in the URL of a deep link, so
 * `asset-gallery-2` is worth more to an operator than a uuid. Determinism also means a
 * test asserts the id it expects instead of matching a pattern.
 *
 * Collision is checked against the WHOLE body, including hidden sections, because the
 * id is the addressing handle for everything — a reused id would make two sections
 * indistinguishable to the inspector and to the server's findings.
 */
export function nextSectionId(
  sections: readonly ViewSectionDefinition[],
  component: string
): string {
  const taken = new Set(sections.map((section) => section.id));
  if (!taken.has(component)) return component;
  for (let suffix = 2; ; suffix += 1) {
    const candidate = `${component}-${suffix}`;
    if (!taken.has(candidate)) return candidate;
  }
}

/** A readable, deterministic, unique group id. */
export function nextGroupId(groups: readonly ViewGroup[], base: string): string {
  const taken = new Set(groups.map((group) => group.id));
  if (!taken.has(base)) return base;
  for (let suffix = 2; ; suffix += 1) {
    const candidate = `${base}-${suffix}`;
    if (!taken.has(candidate)) return candidate;
  }
}

// Reading

/** The body's sections, always an array. */
export function sectionsOf(body: ViewDefinitionBody): ViewSectionDefinition[] {
  return body.sections ?? [];
}

/** The body's groups, always an array, treated as ORDERED. */
export function groupsOf(body: ViewDefinitionBody): ViewGroup[] {
  return body.groups ?? [];
}

/** Whether this view groups its content — the all-or-nothing rule's antecedent. */
export function isGrouped(body: ViewDefinitionBody): boolean {
  return groupsOf(body).length > 0;
}

/**
 * A copy of `value` without `key`.
 *
 * Spread-and-delete rather than the destructure-and-ignore idiom: the latter needs a
 * binding nothing reads, which is a lint suppression at six call sites. Clearing a key is
 * how this module says "absent" — the contract treats an absent `visible` as visible and
 * an absent `label` as the designed fallback, so writing `undefined` would be a different
 * document.
 */
/**
 * Deep value equality for the JSON these documents are made of.
 *
 * `JSON.stringify` comparison was ORDER-SENSITIVE: a patch that rebuilt an object with the
 * same values in a different key order read as a change, so a no-op edit returned a new
 * body, marked the draft dirty and re-rendered every consumer. Key order is not content in
 * a JSON document — the server parses both spellings to the same dict — so the comparison
 * has to agree with that.
 */
export function sameJson(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, index) => sameJson(item, b[index]));
  }
  const left = a as Record<string, unknown>;
  const right = b as Record<string, unknown>;
  const keys = Object.keys(left);
  if (keys.length !== Object.keys(right).length) return false;
  return keys.every((key) => key in right && sameJson(left[key], right[key]));
}

function omit<T extends object, K extends keyof T>(value: T, key: K): Omit<T, K> {
  const next = { ...value };
  delete next[key];
  return next;
}

/** A section by id, or `undefined`. */
export function sectionById(
  body: ViewDefinitionBody,
  sectionId: string
): ViewSectionDefinition | undefined {
  return sectionsOf(body).find((section) => section.id === sectionId);
}

/** Whether a section renders for a reader. Absent `visible` means visible. */
export function isVisible(section: ViewSectionDefinition): boolean {
  return section.visible !== false;
}

/**
 * Replace one section by id, leaving every other identity untouched.
 *
 * Returns the SAME body when the updater returns the same section — an updater that
 * declines an edit (setting a zone on a rail section) must not produce a new body, or
 * the dirty flag would report an edit that did not happen and an author would be
 * offered a save with nothing in it.
 */
function withSection(
  body: ViewDefinitionBody,
  sectionId: string,
  update: (section: ViewSectionDefinition) => ViewSectionDefinition
): ViewDefinitionBody {
  const sections = sectionsOf(body);
  const index = sections.findIndex((section) => section.id === sectionId);
  if (index < 0) return body;
  const updated = update(sections[index]);
  if (updated === sections[index]) return body;
  const next = [...sections];
  next[index] = updated;
  return { ...body, sections: next };
}

// Adding, moving, duplicating, deleting

/**
 * The placement a NEW section should carry, given where it landed.
 *
 * `undefined` for a groupless view: a section with no placement renders in the content
 * flow, which is what a groupless view is. For a grouped view the section MUST name a
 * group, so it inherits the neighbour's — dropping a section beside the Cast table
 * puts it in the Cast band, which is the only reading of that gesture that is not a
 * surprise.
 */
function placementForNewSection(
  body: ViewDefinitionBody,
  neighbour: ViewSectionDefinition | undefined
): ViewGroupPlacement | undefined {
  if (!isGrouped(body)) return undefined;
  const inherited = neighbour ? groupOf(neighbour) : null;
  const group = inherited ?? groupsOf(body)[0]?.id;
  return group === undefined ? undefined : { group };
}

/**
 * Insert a new section of `component` at `index`.
 *
 * `index` is clamped, so a drop past the end appends rather than creating a hole. The
 * new section carries **no `visible` flag** — absent means visible, and writing
 * `visible: true` would put a redundant key in every authored document.
 */
export function addSection(
  body: ViewDefinitionBody,
  component: ViewComponentKey,
  index?: number
): { body: ViewDefinitionBody; section: ViewSectionDefinition } {
  const sections = sectionsOf(body);
  const at = clampIndex(index ?? sections.length, sections.length);
  // The section being pushed DOWN is the neighbour, falling back to the one above when
  // the insert appends. A drop in the visual gap at a band boundary therefore joins the
  // band below, which is the band the author's cursor was pointing into.
  const neighbour = sections[at] ?? sections[at - 1];
  const placement = placementForNewSection(body, neighbour);
  const section: ViewSectionDefinition = {
    id: nextSectionId(sections, component),
    component,
    ...(placement === undefined ? {} : { placement }),
  };
  const next = [...sections];
  next.splice(at, 0, section);
  return { body: { ...body, sections: next }, section };
}

function clampIndex(index: number, length: number): number {
  if (!Number.isFinite(index) || index < 0) return 0;
  return Math.min(Math.trunc(index), length);
}

/**
 * Move a section to a new index in DOCUMENT order.
 *
 * Document order is what the renderer reads and what the band members inherit, so one
 * ordering operation serves both the drag and the keyboard controls. A move that would
 * leave the array unchanged returns the same body identity, so a no-op keypress does
 * not mark the draft dirty.
 */
export function moveSection(
  body: ViewDefinitionBody,
  sectionId: string,
  toIndex: number
): ViewDefinitionBody {
  const sections = sectionsOf(body);
  const from = sections.findIndex((section) => section.id === sectionId);
  if (from < 0) return body;
  const to = clampIndex(toIndex, sections.length - 1);
  if (to === from) return body;
  const next = [...sections];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return { ...body, sections: next };
}

/**
 * Move a section so that it lands BEFORE whatever currently occupies `insertAt`.
 *
 * The canvas's gaps are insertion points, and an insertion point is not a destination
 * index: {@link moveSection} splices the section OUT first, so for a downward move the
 * two differ by one and a drag onto the gap after the next section overshoots it. The
 * conversion belongs here, next to the function whose convention makes it necessary,
 * rather than at each call site that has to remember which of the two it is holding.
 */
export function moveSectionBefore(
  body: ViewDefinitionBody,
  sectionId: string,
  insertAt: number
): ViewDefinitionBody {
  const sections = sectionsOf(body);
  const from = sections.findIndex((section) => section.id === sectionId);
  if (from < 0) return body;
  const target = clampIndex(insertAt, sections.length);
  // Removing the section first shifts every later position down by one.
  return moveSection(body, sectionId, target > from ? target - 1 : target);
}

/**
 * Move a section one step up or down — the keyboard equivalent of a drag.
 *
 * Steps within the section's own BAND, not the raw array: in a grouped view the
 * sections between two members of one group belong to other groups, so a raw
 * index ±1 would silently move the section out of its band. An author pressing
 * "move down" on the last member of a band expects nothing to happen, not a
 * regrouping.
 */
export function nudgeSection(
  body: ViewDefinitionBody,
  sectionId: string,
  direction: -1 | 1
): ViewDefinitionBody {
  const sections = sectionsOf(body);
  const section = sections.find((candidate) => candidate.id === sectionId);
  if (!section) return body;

  // Steps within the section's COLUMN, because that is the vertical list the author sees
  // on the canvas. In a single-column region every member shares the one column.
  const preset = lanePresetOf(body, section);
  const zone = effectiveZone(section, preset);
  const peers = sections.filter(
    (candidate) =>
      sameLane(candidate, section) &&
      (isRailPlacement(section.placement) || effectiveZone(candidate, preset) === zone)
  );
  const positionInLane = peers.findIndex((candidate) => candidate.id === sectionId);
  const neighbour = peers[positionInLane + direction];
  if (!neighbour) return body;

  return moveSection(
    body,
    sectionId,
    sections.findIndex((candidate) => candidate.id === neighbour.id)
  );
}

/** Whether two sections share a lane: the rail, or the same group, or the flow. */
function sameLane(a: ViewSectionDefinition, b: ViewSectionDefinition): boolean {
  const aRail = isRailPlacement(a.placement);
  const bRail = isRailPlacement(b.placement);
  if (aRail || bRail) return aRail && bRail;
  return groupOf(a) === groupOf(b);
}

/**
 * Copy a section, inserted directly after the original.
 *
 * Everything is copied except the id — including `visible: false`, because duplicating
 * a hidden section to get a visible one is not what the gesture says.
 *
 * **The section's ACTION SLOTS are copied too, re-pointed at the new id.** A duplicate is
 * a copy of a configuration, and the workflow rows an author attached to the section are
 * part of that configuration; dropping them made the copy quietly less configured than the
 * original, which is the kind of loss a duplicate gesture must not cause.
 */
export function duplicateSection(
  body: ViewDefinitionBody,
  sectionId: string
): { body: ViewDefinitionBody; section: ViewSectionDefinition | null } {
  const sections = sectionsOf(body);
  const index = sections.findIndex((section) => section.id === sectionId);
  if (index < 0) return { body, section: null };
  const original = sections[index];
  const copy: ViewSectionDefinition = {
    ...structuredCloneish(original),
    id: nextSectionId(sections, original.component),
  };
  const next = [...sections];
  next.splice(index + 1, 0, copy);
  const owned = actionsOf(body)
    .filter((slot) => slot.sectionId === sectionId)
    .map((slot) => ({ ...structuredCloneish(slot), sectionId: copy.id }));
  const withSections: ViewDefinitionBody = { ...body, sections: next };
  return {
    body:
      owned.length > 0
        ? { ...withSections, actions: [...actionsOf(body), ...owned] }
        : withSections,
    section: copy,
  };
}

/**
 * A deep-enough copy for a section.
 *
 * `structuredClone` is not available in every environment this runs in (older
 * jsdom), and a section is JSON by contract — it came off the wire — so a JSON
 * round-trip is both sufficient and honest about what a section is.
 */
function structuredCloneish<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

/**
 * Remove a section, returning what was removed and from where.
 *
 * The caller needs both to offer an undo that restores the section to its own place
 * rather than to the end — a delete that "undoes" by appending is not an undo.
 *
 * **The section's ACTION SLOTS go with it, and come back with it.** A `section`, `row` or
 * `selection` slot naming a section that no longer exists is `ENTITYVIEW-016`, which is
 * blocking — so leaving one behind would turn a delete into a document that cannot be
 * saved, with the finding pointing at a section the author can no longer see. They ride on
 * `RemovedSection` so the undo is symmetric; a delete that silently dropped an author's
 * workflow rows would be a different kind of loss.
 */
export function deleteSection(
  body: ViewDefinitionBody,
  sectionId: string
): { body: ViewDefinitionBody; removed: RemovedSection | null } {
  const sections = sectionsOf(body);
  const index = sections.findIndex((section) => section.id === sectionId);
  if (index < 0) return { body, removed: null };
  const next = [...sections];
  const [section] = next.splice(index, 1);
  const owned = actionsOf(body)
    .map((slot, position) => ({ slot, position }))
    .filter((entry) => entry.slot.sectionId === sectionId);
  return {
    body: removeActionsForSection({ ...body, sections: next }, sectionId),
    removed: { section, index, actions: owned },
  };
}

/** Put a removed section back exactly where it was, with the slots it owned. */
export function restoreSection(
  body: ViewDefinitionBody,
  removed: RemovedSection
): ViewDefinitionBody {
  const sections = sectionsOf(body);
  // A section restored under an id something else has taken since would shadow it.
  if (sections.some((section) => section.id === removed.section.id)) return body;
  const next = [...sections];
  next.splice(clampIndex(removed.index, next.length), 0, removed.section);
  let restored: ViewDefinitionBody = { ...body, sections: next };
  for (const { slot, position } of removed.actions ?? []) {
    const actions = [...actionsOf(restored)];
    actions.splice(clampIndex(position, actions.length), 0, slot);
    restored = { ...restored, actions };
  }
  return restored;
}

// Per-section properties

/**
 * Hide or show a section. Hiding PERSISTS it — that is the whole point of the control.
 *
 * Showing deletes the key rather than writing `visible: true`, so a round trip through
 * hide and show leaves the document byte-identical to how it started.
 */
export function setSectionVisible(
  body: ViewDefinitionBody,
  sectionId: string,
  visible: boolean
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    if (visible) return section.visible === undefined ? section : omit(section, 'visible');
    return section.visible === false ? section : { ...section, visible: false };
  });
}

/**
 * Set a section's label, or clear it.
 *
 * A whitespace-only label clears the key instead of storing `""`: the renderer falls
 * back to a designed "Untitled section" string, and an empty string would render as an
 * empty heading rather than reaching that fallback.
 *
 * The stored value is the author's text VERBATIM, trimmed only for that emptiness
 * decision. Trimming the stored value looks harmless and is not: the inspector's field
 * is controlled off this document, so a per-keystroke trim deletes the space in
 * `Cast Members` as it is typed and no multi-word label can be entered at all.
 */
export function setSectionLabel(
  body: ViewDefinitionBody,
  sectionId: string,
  label: string
): ViewDefinitionBody {
  const blank = label.trim() === '';
  return withSection(body, sectionId, (section) => {
    if (blank) return section.label === undefined ? section : omit(section, 'label');
    return section.label === label ? section : { ...section, label };
  });
}

/** Move a section to the identity rail, or back into the content region. */
export function setSectionRail(
  body: ViewDefinitionBody,
  sectionId: string,
  rail: boolean
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    if (rail) {
      return isRailPlacement(section.placement)
        ? section
        : { ...section, placement: { rail: true } };
    }
    if (!isRailPlacement(section.placement)) return section;
    const placement = placementForNewSection(body, undefined);
    if (placement === undefined) return omit(section, 'placement');
    return { ...section, placement };
  });
}

/**
 * Move a content section into a group.
 *
 * Refuses to produce the mixed state the server rejects: in a grouped view, `null`
 * (no group) is not an option, so it is coerced to the first group. A caller wanting a
 * groupless view deletes the groups instead — {@link deleteGroup} handles the members.
 */
export function setSectionGroup(
  body: ViewDefinitionBody,
  sectionId: string,
  groupId: string | null
): ViewDefinitionBody {
  const declared = groupsOf(body);
  // A group id the body does not declare would place content in a band the renderer
  // cannot draw and the server refuses. Coerced to the same fallback as `null`.
  const requested =
    groupId !== null && declared.some((group) => group.id === groupId) ? groupId : null;
  const target = requested ?? (isGrouped(body) ? declared[0]?.id : undefined);
  return withSection(body, sectionId, (section) => {
    const current = section.placement as ViewGroupPlacement | undefined;
    const rest = isRailPlacement(section.placement) ? {} : { ...current };
    if (target === undefined) {
      if (!isRailPlacement(section.placement) && groupOf(section) === null) return section;
      const withoutGroup = omit(rest, 'group');
      return Object.keys(withoutGroup).length > 0
        ? { ...section, placement: withoutGroup }
        : omit(section, 'placement');
    }
    if (!isRailPlacement(section.placement) && groupOf(section) === target) return section;
    return { ...section, placement: { ...rest, group: target } };
  });
}

/**
 * Set a content section's zone. Meaningful in `stacked` only; persisted in both.
 *
 * The equality guard is not an optimisation. `zoneOf` reports the DEFAULT zone for a
 * section that states none, so the select displays `a` for a document that says nothing —
 * and react-stately re-fires `onSelectionChange` for the already-selected key. Without the
 * guard, merely opening the inspector and touching the control wrote `{zone: 'a'}` into a
 * placement that had been silent, which is a diff the author never asked for.
 */
export function setSectionZone(
  body: ViewDefinitionBody,
  sectionId: string,
  zone: ViewZone
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    if (isRailPlacement(section.placement)) return section;
    // Against the EFFECTIVE zone, not the stated one: a silent placement already IS zone
    // `a`, so writing the key would be a diff with no change of meaning.
    if (zoneOf(section) === zone) return section;
    const current = (section.placement as ViewGroupPlacement | undefined) ?? {};
    return { ...section, placement: { ...current, zone } };
  });
}

/**
 * Set a content section's column span.
 *
 * Writes `placement.span`, not `style.span`. Both exist in the contract and
 * `layout.ts` resolves placement first; authoring exactly one is what keeps that
 * tiebreak from ever mattering.
 *
 * Guarded for the same reason as {@link setSectionZone}: `spanOf` reports the default for a
 * silent placement, so a re-fire of the displayed key would write it.
 */
export function setSectionSpan(
  body: ViewDefinitionBody,
  sectionId: string,
  span: ViewSpan
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    if (isRailPlacement(section.placement)) return section;
    if (spanOf(section) === span) return section;
    const current = (section.placement as ViewGroupPlacement | undefined) ?? {};
    return { ...section, placement: { ...current, span } };
  });
}

// Region layout: column presets

/**
 * The preset a lane is laid out with, resolved the way the page resolves it.
 *
 * A lane is a group's body (`groupId`), or the groupless flow (`null`). The stated preset is
 * the group's `columns` or the body's; whether it is `two` or, in a rail view that states
 * nothing, `one` is `resolveRegionColumns`' decision, shared with the renderer so the canvas,
 * the inspector and the page cannot disagree.
 */
export function laneColumnsOf(body: ViewDefinitionBody, groupId: string | null): ViewColumns {
  const members = sectionsOf(body).filter(
    (section) => !isRailPlacement(section.placement) && groupOf(section) === groupId
  );
  const stated =
    groupId === null ? body.columns : groupsOf(body).find((group) => group.id === groupId)?.columns;
  return resolveRegionColumns(members, stated, resolveArrangement(body));
}

/** {@link laneColumnsOf} for the lane a section sits in. */
export function lanePresetOf(
  body: ViewDefinitionBody,
  section: ViewSectionDefinition
): ViewColumns {
  return laneColumnsOf(body, groupOf(section));
}

/**
 * Set a group's column preset, or clear it (`null`).
 *
 * Only the preset changes. Every section keeps the zone and span it states, because the
 * renderer decides where a placement the preset cannot honour draws (the last zone it has,
 * a clamped span) and the server reports it as advisory ENTITYVIEW-048; switching back
 * restores the authored layout. Choosing the preset a group already resolves to, while it
 * states none, writes nothing: that would be a diff with no change of meaning.
 */
export function setGroupColumns(
  body: ViewDefinitionBody,
  groupId: string,
  columns: ViewColumns | null
): ViewDefinitionBody {
  const groups = groupsOf(body);
  const index = groups.findIndex((group) => group.id === groupId);
  if (index < 0) return body;
  const group = groups[index];
  if (columns === null) {
    if (group.columns === undefined) return body;
  } else if (group.columns === columns) {
    return body;
  } else if (group.columns === undefined && laneColumnsOf(body, groupId) === columns) {
    return body;
  }
  const next = [...groups];
  next[index] = columns === null ? omit(group, 'columns') : { ...group, columns };
  return { ...body, groups: next };
}

/** Set the page-level grid's column preset (groupless views, rail content region), or clear it. */
export function setPageColumns(
  body: ViewDefinitionBody,
  columns: ViewColumns | null
): ViewDefinitionBody {
  if (columns === null) return body.columns === undefined ? body : omit(body, 'columns');
  if (body.columns === columns) return body;
  if (body.columns === undefined && laneColumnsOf(body, null) === columns) return body;
  return { ...body, columns };
}

// Groups

/**
 * Add a group — and, on the FIRST one, a second group holding what already existed.
 *
 * The AC's "first group creates two incl. Overview" is not a flourish: a view with one
 * new empty group and a pile of groupless sections is exactly the mixture the server
 * refuses. So the first grouping operation migrates every existing content section
 * into an "Overview" band, and the group the author asked for is created after it,
 * empty, ready to receive drops.
 *
 * Rail sections are left alone — they are not content sections and the rule does not
 * reach them.
 */
export function createGroup(
  body: ViewDefinitionBody,
  label: string,
  overviewLabel: string
): { body: ViewDefinitionBody; group: ViewGroup } {
  const existing = groupsOf(body);
  const first = existing.length === 0;
  const sections = sectionsOf(body);

  const groups: ViewGroup[] = [...existing];
  let migrated = sections;

  if (first) {
    const overview: ViewGroup = { id: OVERVIEW_GROUP_ID, label: overviewLabel };
    groups.push(overview);
    migrated = sections.map((section) =>
      isRailPlacement(section.placement)
        ? section
        : {
            ...section,
            placement: {
              ...(section.placement as ViewGroupPlacement | undefined),
              group: overview.id,
            },
          }
    );
  }

  const group: ViewGroup = { id: nextGroupId(groups, slugify(label)), label };
  groups.push(group);
  return { body: { ...body, groups, sections: migrated }, group };
}

/**
 * Set a group's label. The chip label follows unless it was authored separately.
 *
 * Stores the author's text verbatim, INCLUDING an empty one. Refusing the empty value
 * here freezes the field at its last character — select-all-delete becomes a no-op and
 * the group can never be renamed to anything shorter. `label` is required by the
 * contract but carries no `minLength`, so an empty one is a legal draft; the canvas
 * renders a placeholder heading for it rather than an empty one, which is where the
 * author sees the consequence.
 */
export function setGroupLabel(
  body: ViewDefinitionBody,
  groupId: string,
  label: string
): ViewDefinitionBody {
  const groups = groupsOf(body);
  if (!groups.some((group) => group.id === groupId && group.label !== label)) return body;
  return {
    ...body,
    groups: groups.map((group) => (group.id === groupId ? { ...group, label } : group)),
  };
}

/**
 * Delete a group, merging its members into the PREVIOUS group.
 *
 * Merging rather than orphaning, for the all-or-nothing reason. Deleting the FIRST
 * group merges into the one after it instead — there is no previous band, and dropping
 * the sections would destroy configured content this renderer is never allowed to
 * drop.
 *
 * Deleting the LAST remaining group ungroups the whole view, which is legal and is the
 * only way back to a groupless composition.
 */
export function deleteGroup(body: ViewDefinitionBody, groupId: string): ViewDefinitionBody {
  const groups = groupsOf(body);
  const index = groups.findIndex((group) => group.id === groupId);
  if (index < 0) return body;

  const remaining = groups.filter((group) => group.id !== groupId);
  const heir = remaining[index - 1] ?? remaining[0];

  const sections = sectionsOf(body).map((section) => {
    if (groupOf(section) !== groupId) return section;
    const current = (section.placement as ViewGroupPlacement | undefined) ?? {};
    if (heir === undefined) {
      const rest = omit(current, 'group');
      return Object.keys(rest).length > 0
        ? { ...section, placement: rest }
        : omit(section, 'placement');
    }
    return { ...section, placement: { ...current, group: heir.id } };
  });

  return { ...body, groups: remaining, sections };
}

/** Move a group in the band order the renderer and the jump chips both read. */
export function moveGroup(
  body: ViewDefinitionBody,
  groupId: string,
  toIndex: number
): ViewDefinitionBody {
  const groups = groupsOf(body);
  const from = groups.findIndex((group) => group.id === groupId);
  if (from < 0) return body;
  const to = clampIndex(toIndex, groups.length - 1);
  if (to === from) return body;
  const next = [...groups];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return { ...body, groups: next };
}

/** A group id from an author's label: lowercase, dash-separated, alphanumeric. */
export function slugify(label: string): string {
  const slug = label
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  // A label of only punctuation would otherwise produce an id of `""`, which the
  // contract's `minLength: 1` refuses and which no placement could ever name.
  return slug === '' ? 'group' : slug;
}

// Bindings, style, editing

/**
 * Set one binding key, or clear it.
 *
 * `null`, `''` and `[]` all CLEAR the key rather than storing an empty value. The server
 * treats `None` and `[]` as absence on purpose — "clearing the last field from a
 * field-group in the editor leaves `fields: []`, and refusing that would make autosave
 * start failing mid-edit" — so writing the empty value would be legal. It is still wrong
 * for a different reason: an absent binding is what makes a component render its designed
 * unbound state, and `{fields: []}` in a stored document is a claim that someone chose
 * emptiness. Clearing the last key removes `bindings` entirely for the same reason.
 */
export function setSectionBinding(
  body: ViewDefinitionBody,
  sectionId: string,
  key: string,
  value: string | string[] | null
): ViewDefinitionBody {
  const cleared = value === null || value === '' || (Array.isArray(value) && value.length === 0);
  return withSection(body, sectionId, (section) => {
    const current = section.bindings ?? {};
    if (cleared) {
      if (!(key in current)) return section;
      const rest = omit(current, key);
      return Object.keys(rest).length > 0
        ? { ...section, bindings: rest }
        : omit(section, 'bindings');
    }
    if (sameBinding(current[key], value)) return section;
    return { ...section, bindings: { ...current, [key]: value } };
  });
}

function sameBinding(current: unknown, next: string | string[]): boolean {
  if (Array.isArray(next)) {
    return (
      Array.isArray(current) &&
      current.length === next.length &&
      current.every((item, index) => item === next[index])
    );
  }
  return current === next;
}

/**
 * Patch a section's `relationshipProfile`.
 *
 * One setter taking a partial rather than six: every key in the block is optional except
 * `relationshipType`, so the form edits one at a time against a block that may not exist
 * yet. A `null` in the patch clears that key.
 *
 * Clearing `relationshipType` removes the WHOLE block, because the contract requires it —
 * a profile without it is structurally invalid, so there is no such thing as "the rest of
 * the profile with no type".
 *
 * ## `previewSize ≤ pageSize` is held HERE
 *
 * `ENTITYVIEW-018` is blocking, and the server compares against the EFFECTIVE page size —
 * `pageSize` when present, the contract's own `25` when absent. Capping the preview input
 * is not enough on its own: lowering `pageSize` afterwards leaves an already-legal
 * `previewSize` above the new ceiling, and the only place that can see both numbers at once
 * is the setter. So the pair is reconciled on every patch that touches either, and the
 * form cannot produce the finding by any order of edits.
 */
export function setRelationshipProfile(
  body: ViewDefinitionBody,
  sectionId: string,
  patch: Partial<Record<keyof ViewRelationshipProfile, unknown>>
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    const current = section.relationshipProfile;
    if (patch.relationshipType === null || patch.relationshipType === '') {
      return current === undefined ? section : omit(section, 'relationshipProfile');
    }
    const next: Record<string, unknown> = { ...(current ?? {}) };
    for (const [key, value] of Object.entries(patch)) {
      if (value === null || value === '' || (Array.isArray(value) && value.length === 0)) {
        delete next[key];
      } else {
        next[key] = value;
      }
    }
    if (typeof next.relationshipType !== 'string' || next.relationshipType === '') {
      // Nothing to hang a profile on yet. Refuse rather than write an invalid block.
      return section;
    }
    clampPreviewToPage(next);
    if (sameJson(next, current ?? {})) return section;
    return { ...section, relationshipProfile: next as unknown as ViewRelationshipProfile };
  });
}

/**
 * The contract's `pageSize` default, mirrored because nothing injects JSON-Schema defaults.
 *
 * The server mirrors the same 25 for exactly this reason — `_relationship_findings` reads
 * `profile.get("pageSize")` and substitutes `DEFAULT_PAGE_SIZE` when it is absent, so a
 * profile that omits `pageSize` is still measured against 25.
 */
export const DEFAULT_PAGE_SIZE = 25;

/** Bring `previewSize` down to the effective page size, in place. */
function clampPreviewToPage(profile: Record<string, unknown>): void {
  const preview = profile.previewSize;
  if (typeof preview !== 'number') return;
  const page = typeof profile.pageSize === 'number' ? profile.pageSize : DEFAULT_PAGE_SIZE;
  if (preview > page) profile.previewSize = page;
}

/**
 * Set or clear a `help-block`'s content.
 *
 * The contract's `helpText` is `{title?, body}` with `body` REQUIRED and the section's
 * `if/then` forbidding the key on any other component — so a blank body is not an empty
 * help block, it is a structurally invalid one. Clearing the body therefore removes the
 * whole key, which is also the state `helpTextOf` reads as "unbound" and the renderer draws
 * its designed authoring-gap state for.
 *
 * A title with no body is the same case: the contract will not carry it, so it is dropped
 * rather than written into a document that cannot be saved.
 */
export function setSectionHelpText(
  body: ViewDefinitionBody,
  sectionId: string,
  patch: { title?: string | null; body?: string | null }
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    const current = section.helpText;
    const next: { title?: string; body?: string } = { ...(current ?? {}) };
    if (patch.title !== undefined) {
      if (patch.title === null || patch.title.trim() === '') delete next.title;
      else next.title = patch.title;
    }
    if (patch.body !== undefined) {
      if (patch.body === null || patch.body.trim() === '') delete next.body;
      else next.body = patch.body;
    }
    if (next.body === undefined) {
      return current === undefined ? section : omit(section, 'helpText');
    }
    if (sameJson(next, current ?? {})) return section;
    return { ...section, helpText: next as NonNullable<ViewSectionDefinition['helpText']> };
  });
}

/**
 * Patch a section's `style` — presets only, and only the presets something reads.
 *
 * `span` is deliberately NOT settable here. Both `placement.span` and `style.span` exist
 * in the contract and `layout.ts` resolves placement first; the Layout group authors
 * `placement.span`, so writing `style.span` too would resurrect a tiebreak that currently
 * cannot matter.
 */
export function setSectionStyle(
  body: ViewDefinitionBody,
  sectionId: string,
  patch: {
    density?: 'compact' | 'comfortable' | null;
    aspect?: ViewAspect | null;
    size?: ViewMapSize | null;
  }
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    const current = section.style;
    const next: Record<string, unknown> = { ...(current ?? {}) };
    for (const [key, value] of Object.entries(patch)) {
      if (value === null || value === undefined) delete next[key];
      else next[key] = value;
    }
    if (sameJson(next, current ?? {})) return section;
    return Object.keys(next).length > 0
      ? { ...section, style: next as ViewSectionStyle }
      : omit(section, 'style');
  });
}

/**
 * Turn per-section inline editing on or off.
 *
 * Off DELETES the key rather than writing `false`, matching the contract's default and
 * this module's convention everywhere else: a round trip leaves the document as it was.
 *
 * This is only the AUTHOR half of a two-key gate — the reader also needs a governed
 * namespace and a server-evaluated `isFieldEditable` — so turning it on grants nothing by
 * itself.
 */
export function setSectionInlineEditing(
  body: ViewDefinitionBody,
  sectionId: string,
  enabled: boolean
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    if (enabled)
      return section.inlineEditing === true ? section : { ...section, inlineEditing: true };
    return section.inlineEditing === undefined ? section : omit(section, 'inlineEditing');
  });
}

/**
 * Put a section on the page's link bus, or take it off.
 *
 * The contract's `linking` defaults to `true` (defaulted IN CODE by the renderer), so the
 * round-trip rule runs the other way from `inlineEditing`: ON deletes the key — an absent
 * key IS linked — and only OFF writes a value, `false`.
 */
export function setSectionLinking(
  body: ViewDefinitionBody,
  sectionId: string,
  enabled: boolean
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    if (enabled) return section.linking === undefined ? section : omit(section, 'linking');
    return section.linking === false ? section : { ...section, linking: false };
  });
}

/** The two per-section empty-handling flags the inspector writes. */
export type SectionEmptyFlag = 'hideEmptyFields' | 'hideWhenEmpty';

/**
 * Set a section's own value for one empty-handling flag, or clear it.
 *
 * `null` DELETES the key: "Page default" is the property being absent, so choosing it
 * round-trips the document to exactly what it was. `true` and `false` are both written
 * explicitly, including a value equal to the built-in one, because an explicit section
 * value is what overrides a page default that says otherwise.
 */
export function setSectionEmptyFlag(
  body: ViewDefinitionBody,
  sectionId: string,
  flag: SectionEmptyFlag,
  value: boolean | null
): ViewDefinitionBody {
  return withSection(body, sectionId, (section) => {
    if (value === null) return section[flag] === undefined ? section : omit(section, flag);
    return section[flag] === value ? section : { ...section, [flag]: value };
  });
}

/**
 * Set the page-wide default for one empty-handling flag, or clear it.
 *
 * The page switch shows the EFFECTIVE state, so the caller passes `null` when the switch
 * lands on the built-in value: flipping back to where the platform already is leaves no
 * trace in the document, and an empty `sectionDefaults` object is removed rather than
 * persisted.
 */
export function setSectionDefault(
  body: ViewDefinitionBody,
  flag: SectionEmptyFlag,
  value: boolean | null
): ViewDefinitionBody {
  const current = body.sectionDefaults ?? {};
  const next: Record<string, boolean> = { ...current };
  if (value === null) delete next[flag];
  else next[flag] = value;
  if (sameJson(next, current)) return body;
  if (Object.keys(next).length === 0) return omit(body, 'sectionDefaults');
  return { ...body, sectionDefaults: next };
}

// The header block

/** Set or clear one single-valued header binding. */
export function setHeaderBinding(
  body: ViewDefinitionBody,
  key: 'titleBinding' | 'thumbnailBinding',
  field: string | null
): ViewDefinitionBody {
  const header = body.header ?? {};
  const cleared = field === null || field === '';
  if (cleared) {
    if (!(key in header)) return body;
    return withHeader(body, omit(header, key));
  }
  if (header[key] === field) return body;
  return withHeader(body, { ...header, [key]: field });
}

/** Replace one ORDERED list of header bindings (subtitles, badges). */
export function setHeaderBindingList(
  body: ViewDefinitionBody,
  key: 'subtitleBindings' | 'badgeBindings',
  fields: readonly string[]
): ViewDefinitionBody {
  const header = body.header ?? {};
  const next = fields.filter((field) => field !== '');
  const current = header[key] ?? [];
  if (next.length === 0) {
    if (!(key in header)) return body;
    return withHeader(body, omit(header, key));
  }
  if (current.length === next.length && current.every((field, i) => field === next[i])) return body;
  return withHeader(body, { ...header, [key]: [...next] });
}

/** Set the header's aspect preset, or clear it back to the renderer's default. */
export function setHeaderAspect(
  body: ViewDefinitionBody,
  aspect: ViewAspect | null
): ViewDefinitionBody {
  const header = body.header ?? {};
  if (aspect === null) {
    if (!('aspect' in header)) return body;
    return withHeader(body, omit(header, 'aspect'));
  }
  if (header.aspect === aspect) return body;
  return withHeader(body, { ...header, aspect });
}

/** The contract's `header.mediaSize` presets. */
export type ViewMediaSize = 'compact' | 'feature';
export const MEDIA_SIZE_PRESETS: readonly ViewMediaSize[] = ['compact', 'feature'];

/**
 * Set the header's media-size preset, or clear it back to the contract default (`compact`).
 * Same round-trip rule as {@link setHeaderAspect}: an absent key IS the default, so
 * clearing deletes the key rather than writing the default value.
 */
export function setHeaderMediaSize(
  body: ViewDefinitionBody,
  mediaSize: ViewMediaSize | null
): ViewDefinitionBody {
  const header = body.header ?? {};
  if (mediaSize === null) {
    if (!('mediaSize' in header)) return body;
    return withHeader(body, omit(header, 'mediaSize'));
  }
  if (header.mediaSize === mediaSize) return body;
  return withHeader(body, { ...header, mediaSize });
}

/**
 * Toggle one boolean header flag.
 *
 * `keyArt` defaults to `false` and `breadcrumb` to `true`, so "off" is a written `false`
 * for one and a deleted key for the other — the round-trip rule again, applied to two
 * different defaults instead of assumed to be one.
 */
export function setHeaderFlag(
  body: ViewDefinitionBody,
  key: 'keyArt' | 'breadcrumb',
  enabled: boolean
): ViewDefinitionBody {
  const header = body.header ?? {};
  const contractDefault = key === 'breadcrumb';
  if (enabled === contractDefault) {
    if (!(key in header)) return body;
    return withHeader(body, omit(header, key));
  }
  if (header[key] === enabled) return body;
  return withHeader(body, { ...header, [key]: enabled });
}

function withHeader(body: ViewDefinitionBody, header: ViewHeader): ViewDefinitionBody {
  return Object.keys(header).length > 0 ? { ...body, header } : omit(body, 'header');
}

// Arrangement and the graph block

/**
 * Switch the page arrangement. LOSSLESS in both directions.
 *
 * Nothing is dropped or rewritten: a `{rail: true}` placement in a `stacked` view is
 * inert but persisted (the renderer says so and keeps it in the leading flow), and a
 * `zone` is only read by the stacked grid but persists in both. So the migration is the
 * key itself — and that is the whole point, because the alternative (stripping rail
 * placements on the way to `stacked`) would destroy an author's rail on a toggle they
 * expect to be reversible.
 *
 * Going BACK to `rail` DELETES the key rather than writing the contract's own default, so a
 * there-and-back switch on the usual document — one that never stated an arrangement,
 * because the schema gives it a default — returns exactly what it started from.
 *
 * A document that stated `arrangement: 'rail'` explicitly comes back with the key absent
 * instead. That is not a loss: `resolveArrangement` maps absent and `'rail'` to the same
 * value and no reader distinguishes them, so the two spellings are one document. Preserving
 * which one was written would need the setter to remember a key it just overwrote, which a
 * pure function over the current body cannot do — and would buy nothing observable.
 */
export function setArrangement(
  body: ViewDefinitionBody,
  arrangement: ViewArrangement
): ViewDefinitionBody {
  if ((body.arrangement ?? 'rail') === arrangement) return body;
  if (arrangement === 'rail') return omit(body, 'arrangement');
  return { ...body, arrangement };
}

/**
 * Patch the graph block, holding its two invariants.
 *
 * - **`enabled` needs a launch point.** `ENTITYVIEW-015` refuses an enabled graph nothing
 *   can open, so enabling with neither point set turns the header action on rather than
 *   writing a document the server will refuse. The form can still turn a point off; what
 *   it cannot do is leave the graph enabled with none.
 * - **`defaultDepth` must be in `allowedDepths`.** `ENTITYVIEW-014`. Narrowing the allowed
 *   set to exclude the current default moves the default onto the nearest allowed depth
 *   rather than leaving a document that opens at a depth it does not offer.
 *
 * Both are enforced HERE rather than in the form, because they are properties of the
 * document and the wizard composes the same block.
 *
 * ## Turning it off UNDOES what turning it on wrote
 *
 * `enabled: false` is the contract's own default, so it is deleted rather than written —
 * the same rule `setHeaderFlag` applies to `keyArt`. And because invariant 1 SYNTHESISES a
 * launch point on enable, a block left holding nothing but launch points is residue from
 * that synthesis, not a configuration: with no graph to open, a launch point has nothing to
 * launch. So it goes too, and enable → disable returns the document it started from. A
 * block that also carries depths or an allow-list is a real configuration and persists
 * whole, launch points included, so re-enabling restores what the author chose.
 */
export function setGraph(
  body: ViewDefinitionBody,
  patch: {
    enabled?: boolean;
    defaultDepth?: number | null;
    allowedDepths?: readonly number[] | null;
    relationshipTypeAllowList?: readonly string[] | null;
    launchPoints?: { headerAction?: boolean; launcherSection?: boolean };
  }
): ViewDefinitionBody {
  const current = body.graph ?? {};
  const next: ViewGraphConfig = { ...current };

  if (patch.enabled === true) next.enabled = true;
  if (patch.enabled === false) delete next.enabled;
  if (patch.launchPoints !== undefined) {
    next.launchPoints = { ...(current.launchPoints ?? {}), ...patch.launchPoints };
  }
  if (patch.allowedDepths !== undefined) {
    if (patch.allowedDepths === null || patch.allowedDepths.length === 0) delete next.allowedDepths;
    else next.allowedDepths = [...patch.allowedDepths].sort((a, b) => a - b);
  }
  if (patch.defaultDepth !== undefined) {
    if (patch.defaultDepth === null) delete next.defaultDepth;
    else next.defaultDepth = patch.defaultDepth;
  }
  if (patch.relationshipTypeAllowList !== undefined) {
    if (patch.relationshipTypeAllowList === null || patch.relationshipTypeAllowList.length === 0)
      delete next.relationshipTypeAllowList;
    else next.relationshipTypeAllowList = [...patch.relationshipTypeAllowList];
  }

  // Invariant 1: an enabled graph has somewhere to be opened from.
  if (next.enabled === true) {
    const launch = next.launchPoints ?? {};
    if (launch.headerAction !== true && launch.launcherSection !== true) {
      next.launchPoints = { ...launch, headerAction: true };
    }
  }
  // Invariant 2: the default depth is one of the offered depths.
  const allowed = next.allowedDepths ?? [];
  if (
    allowed.length > 0 &&
    next.defaultDepth !== undefined &&
    !allowed.includes(next.defaultDepth)
  ) {
    next.defaultDepth = nearest(allowed, next.defaultDepth);
  }
  // Invariant 1, inverted: launch points with no graph to open are residue from the
  // synthesis above, not a configuration the author expressed.
  if (next.enabled !== true && Object.keys(next).length === 1 && next.launchPoints !== undefined) {
    delete next.launchPoints;
  }

  if (sameJson(next, current)) return body;
  return Object.keys(next).length > 0 ? { ...body, graph: next } : omit(body, 'graph');
}

function nearest(values: readonly number[], target: number): number {
  return values.reduce((best, value) =>
    Math.abs(value - target) < Math.abs(best - target) ? value : best
  );
}

// Action slots

/**
 * The placements an author may add.
 *
 * `relationship-contextual` is absent: the contract RESERVES it, the runtime withholds it
 * (`action_slots.WITHHELD_UNPLACEABLE`), and nothing draws it — so offering it would author
 * the dead affordance this feature has removed repeatedly.
 */
export type ActionSlotPlacement = 'header' | 'section' | 'row' | 'selection';

/** The action slots of a body, always an array. */
export function actionsOf(body: ViewDefinitionBody): ViewActionSlot[] {
  return body.actions ?? [];
}

/**
 * Append a workflow-trigger slot.
 *
 * `workflowId` starts empty: the author picks the pipeline afterwards from the inspector's
 * workflow picker (the pipelines list is the catalogue; this used to be a typed id while
 * no catalogue existed). An empty id is structurally invalid (`minLength: 1`), which is why
 * the row is added in an unsaveable state ON PURPOSE: the row exists so it can be filled,
 * and the save that refuses it names the row.
 */
export function addActionSlot(
  body: ViewDefinitionBody,
  placement: ActionSlotPlacement,
  sectionId?: string
): { body: ViewDefinitionBody; index: number } {
  const actions = actionsOf(body);
  const slot: ViewActionSlot = {
    placement,
    actionType: 'workflow-trigger',
    workflowId: '',
    // Every placement but `header` is section-bearing, and ENTITYVIEW-016 refuses one whose
    // section does not resolve — so the id is attached for all three rather than for
    // `section` alone. This was widened from `'header' | 'section'`, when `row` and
    // `selection` were unauthorable in-product.
    ...(placement !== 'header' && sectionId ? { sectionId } : {}),
  };
  return { body: { ...body, actions: [...actions, slot] }, index: actions.length };
}

/** Patch one action slot by index. */
export function setActionSlot(
  body: ViewDefinitionBody,
  index: number,
  patch: { workflowId?: string; label?: string | null }
): ViewDefinitionBody {
  const actions = actionsOf(body);
  if (index < 0 || index >= actions.length) return body;
  const current = actions[index];
  const next: Record<string, unknown> = { ...current };
  if (patch.workflowId !== undefined) next.workflowId = patch.workflowId;
  if (patch.label !== undefined) {
    if (patch.label === null || patch.label.trim() === '') delete next.label;
    else next.label = patch.label;
  }
  if (sameJson(next, current)) return body;
  const updated = [...actions];
  updated[index] = next as unknown as ViewActionSlot;
  return { ...body, actions: updated };
}

/** Remove one action slot by index. */
export function removeActionSlot(body: ViewDefinitionBody, index: number): ViewDefinitionBody {
  const actions = actionsOf(body);
  if (index < 0 || index >= actions.length) return body;
  const next = actions.filter((_, i) => i !== index);
  return next.length > 0 ? { ...body, actions: next } : omit(body, 'actions');
}

/**
 * Drop every action slot a section owned, used when the section goes.
 *
 * An orphaned slot is `ENTITYVIEW-016` — blocking — so leaving one behind would make a
 * delete produce a document that cannot be saved, with the finding pointing at a section
 * the author can no longer see.
 */
export function removeActionsForSection(
  body: ViewDefinitionBody,
  sectionId: string
): ViewDefinitionBody {
  const actions = actionsOf(body);
  const next = actions.filter((slot) => slot.sectionId !== sectionId);
  if (next.length === actions.length) return body;
  return next.length > 0 ? { ...body, actions: next } : omit(body, 'actions');
}
