/**
 * The canvas's drop targets: what a gap MEANS, not what index it happens to sit at.
 *
 * ## A slot names a neighbour, not a number
 *
 * The first version of this module identified a gap by the definition index it inserted
 * at. Two things went wrong with that, and both were invisible until the ids were listed
 * side by side:
 *
 * - **Collisions.** The trailing gap of one band and the leading gap of the next resolve
 *   to the SAME index, as does the last flow gap and the end-of-canvas add zone. dnd-kit
 *   keys its droppable map by id, so one rect of each pair was silently dropped and the
 *   target at a band boundary was dead.
 * - **Ambiguity.** Those two colliding slots are not the same operation — one joins the
 *   band above, the other the band below — and an index cannot tell them apart.
 *
 * So a slot names the section it inserts BEFORE, or the lane it appends to. Both are
 * unique per visual position, and both carry the lane explicitly, which is what lets the
 * drop place a section in the band the author pointed at rather than in whichever band
 * the neighbouring index happened to belong to.
 *
 * ## Resolution is a pure function of the live body
 *
 * {@link resolveDropSlot} turns a slot into `{ index, groupId }` against the body as it
 * is AT DROP TIME. Nothing is captured when the target renders, so a slot cannot go stale
 * between the drag starting and the drop landing.
 *
 * A `.ts` module rather than exports from the canvas component: exporting a FUNCTION from
 * a `.tsx` file costs a `react-refresh/only-export-components` warning each, against a
 * warning budget this repo keeps at zero headroom.
 */

import {
  columnCount,
  effectiveZone,
  groupOf,
  isRailPlacement,
  type ViewDefinitionBody,
  type ViewZone,
} from '@/features/entities/view-renderer';
import { groupsOf, laneColumnsOf, sectionsOf } from './composition';

/** The groupless flow, spelled for a slot id. Never a legal group id (those are non-empty). */
const NO_GROUP = '';

/** What a gap on the canvas means. */
export type DropSlot =
  /** Insert immediately before this section, joining its lane. */
  | { kind: 'before'; sectionId: string }
  /** Append to the end of a lane: a group's band, or the groupless flow. */
  | { kind: 'lane-end'; groupId: string | null }
  /**
   * Append to the end of ONE COLUMN of a lane. Offered only where the lane's preset has more
   * than one column, so a drop can name the column the author pointed at.
   */
  | { kind: 'zone-end'; groupId: string | null; zone: ViewZone }
  /** Append to the end of the definition — the add zone. */
  | { kind: 'end' };

/** The dnd id for a slot. Unique per visual position by construction. */
export function dropSlotId(slot: DropSlot): string {
  if (slot.kind === 'before') return `gap:before:${slot.sectionId}`;
  if (slot.kind === 'lane-end') return `gap:lane-end:${slot.groupId ?? NO_GROUP}`;
  // The zone is one character and comes first, so a group id containing a colon still parses.
  if (slot.kind === 'zone-end') return `gap:zone-end:${slot.zone}:${slot.groupId ?? NO_GROUP}`;
  return 'gap:end';
}

/**
 * The slot a dnd id names, or `null` when it names none.
 *
 * Splits on the first two separators only: a section id carries no pattern constraint in
 * the contract, so it may legitimately contain a colon.
 */
export function parseDropSlot(id: string): DropSlot | null {
  if (id === 'gap:end') return { kind: 'end' };
  if (id.startsWith('gap:before:')) {
    const sectionId = id.slice('gap:before:'.length);
    return sectionId === '' ? null : { kind: 'before', sectionId };
  }
  if (id.startsWith('gap:zone-end:')) {
    const rest = id.slice('gap:zone-end:'.length);
    const zone = rest.charAt(0);
    if ((zone !== 'a' && zone !== 'b' && zone !== 'c') || rest.charAt(1) !== ':') return null;
    const groupId = rest.slice(2);
    return { kind: 'zone-end', zone, groupId: groupId === NO_GROUP ? null : groupId };
  }
  if (id.startsWith('gap:lane-end:')) {
    const groupId = id.slice('gap:lane-end:'.length);
    return { kind: 'lane-end', groupId: groupId === NO_GROUP ? null : groupId };
  }
  return null;
}

/** Where a slot inserts, resolved against the body as it is now. */
export interface ResolvedDrop {
  /** The definition index to insert AT — i.e. before whatever currently occupies it. */
  index: number;
  /**
   * The group the dropped section must end up in, or `null` for the groupless flow.
   *
   * Set explicitly rather than inherited from the neighbouring index, so a drop at a
   * band boundary joins the band the author pointed into.
   */
  groupId: string | null;
  /**
   * The column the dropped section must end up in, or `null` to leave its zone alone.
   *
   * Set by a drop that points at a column: before a neighbour (its column, so the section
   * joins the column it was dropped into) or at the end of a column. `null` for a drop into
   * a single-column lane, where there is no column to choose.
   */
  zone: ViewZone | null;
}

/**
 * Resolve a slot against a body.
 *
 * Total: a slot naming a section that no longer exists, or a band that has been deleted,
 * resolves to the end of the definition rather than to a wrong position.
 */
export function resolveDropSlot(body: ViewDefinitionBody, slot: DropSlot): ResolvedDrop {
  const sections = sectionsOf(body);

  if (slot.kind === 'before') {
    const index = sections.findIndex((section) => section.id === slot.sectionId);
    if (index < 0) return { index: sections.length, groupId: fallbackGroup(body), zone: null };
    const neighbour = sections[index];
    const lane = groupOf(neighbour);
    const preset = laneColumnsOf(body, lane);
    return {
      index,
      groupId: lane,
      zone:
        isRailPlacement(neighbour.placement) || columnCount(preset) < 2
          ? null
          : effectiveZone(neighbour, preset),
    };
  }

  if (slot.kind === 'zone-end') {
    const lane =
      slot.groupId !== null && groupsOf(body).some((group) => group.id === slot.groupId)
        ? slot.groupId
        : null;
    const preset = laneColumnsOf(body, lane);
    // One past the last member of THAT COLUMN; an empty column goes after the lane's last
    // member, so the section lands inside the band rather than at the end of the page.
    let lastInColumn = -1;
    let lastInLane = -1;
    sections.forEach((section, index) => {
      if (isRailPlacement(section.placement) || groupOf(section) !== lane) return;
      lastInLane = index;
      if (effectiveZone(section, preset) === slot.zone) lastInColumn = index;
    });
    const last = lastInColumn >= 0 ? lastInColumn : lastInLane;
    return {
      index: last < 0 ? sections.length : last + 1,
      groupId: lane ?? fallbackGroup(body),
      zone: slot.zone,
    };
  }

  if (slot.kind === 'lane-end') {
    // A band the body no longer declares is not a lane; it resolves like the groupless
    // flow rather than like some other band that happens to be nearby.
    const lane =
      slot.groupId !== null && groupsOf(body).some((group) => group.id === slot.groupId)
        ? slot.groupId
        : null;
    // One past the last member of THAT lane. The rail is not part of any content lane, and
    // an empty band has no member at all — both append at the end of the definition.
    let last = -1;
    sections.forEach((section, index) => {
      if (isRailPlacement(section.placement)) return;
      if (groupOf(section) === lane) last = index;
    });
    return {
      index: last < 0 ? sections.length : last + 1,
      // A grouped view has no groupless lane — the all-or-nothing rule — so resolution
      // names the band the model would coerce to instead of reporting a lane that cannot
      // exist and letting the coercion happen invisibly.
      groupId: lane ?? fallbackGroup(body),
      zone: null,
    };
  }

  return { index: sections.length, groupId: fallbackGroup(body), zone: null };
}

/** A grouped view has no groupless lane, so the fallback is its first band. */
function fallbackGroup(body: ViewDefinitionBody): string | null {
  return groupsOf(body)[0]?.id ?? null;
}

// Drag sources on the canvas

const SECTION_DRAG_PREFIX = 'section:';

/**
 * The dnd id for a section already on the canvas.
 *
 * Prefixed so a drag id can be told apart from a library id without consulting either
 * catalogue — the drop handler has to know which of the two operations it is performing
 * before it can resolve anything, and a bare section id would be indistinguishable from
 * a library item id whose author happened to pick the same string.
 */
export const sectionDragId = (sectionId: string) => `${SECTION_DRAG_PREFIX}${sectionId}`;

/** The section a canvas drag id names, or `null` when the id is not one. */
export function sectionIdFromDragId(id: string): string | null {
  if (!id.startsWith(SECTION_DRAG_PREFIX)) return null;
  const sectionId = id.slice(SECTION_DRAG_PREFIX.length);
  return sectionId === '' ? null : sectionId;
}
