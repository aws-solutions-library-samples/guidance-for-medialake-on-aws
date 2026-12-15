/**
 * The section LINK BUS — the page-scoped store linked sections talk through
 *.
 *
 * Sections in one view bound to the same `(relationshipType, direction)` are linked BY
 * DEFAULT: hovering a card raises the matching pin, a timeline bar's period dims the pins
 * and fades the cards whose edges fall outside it, and a `map-linked-cards` card's ⌖
 * centres the map on its pin. Implicit linking (F7) rather than an authored
 * `linkedSections` list, because the common case — a map and a card list on the same
 * relationship — must need no configuration. A section opts out with `linking: false`.
 *
 * ## Shape
 *
 * Three channels, each a record keyed by {@link linkKeyOf}:
 *
 * - `hover` — the counterpart ENTITY id under the pointer or focus, or `null`;
 * - `brush` — a period `{start, end}` (epoch ms, inclusive), or `null`;
 * - `pan`   — the last pan request: the counterpart id plus a sequence number, so asking
 *   twice for the same pin (after panning away by hand) is still a NEW request.
 *
 * plus `panTargets`, a count of mounted maps per key. A card's ⌖ renders only when some
 * map is actually listening — a pan affordance with nothing to pan is the dead control
 * this feature has always refused.
 *
 * And `pins`: the number (and category ring) each mounted map DRAWS for a counterpart, per
 * publishing map. A linked card wears that number as a badge, so a reader matches card
 * and pin without hovering. A map publishes only the pins it actually draws as numbered
 * pins on a rendered basemap — not while the style loads, not with no basemap, not a pin
 * merged into a cluster — so a card never shows a number the reader cannot find on a map.
 * Two maps that number the same counterpart differently give it NO badge: either number
 * would be wrong for one of them.
 *
 * ## Why a vanilla store per page, behind a context
 *
 * The state is PAGE-scoped: navigating from one entity to another keeps `EntityViewRoute`
 * mounted (the route component is not keyed on the id), and a hover or brush from the
 * previous page must not survive into the next one. `LinkBusProvider` creates one store
 * per scope (`entityId`) — the `playerTimeStore` precedent of one vanilla store per owner
 * — and the builder's preview gets its own for free because it renders the same
 * composition. Only selector hooks and one actions hook are exported (`LinkBusContext`);
 * the store itself never leaves this pair of modules.
 */

import { createStore, type StoreApi } from 'zustand/vanilla';
import type { CategorySlot, LinkBrush } from './linkedRows';
import type { ViewSectionDefinition } from '../types';

/** One pan request. `seq` makes a repeated request for the same pin a new one. */
export interface LinkPan {
  counterpartId: string;
  seq: number;
}

/** What a map draws for one counterpart: its pin number and category ring. */
export interface PinBadge {
  index: number;
  slot: CategorySlot | null;
}

/** One map's drawn pins, by counterpart ENTITY id. */
export type PinBadges = Readonly<Record<string, PinBadge>>;

export interface LinkBusActions {
  setHover: (key: string, counterpartId: string | null) => void;
  setBrush: (key: string, brush: LinkBrush | null) => void;
  requestPan: (key: string, counterpartId: string) => void;
  /** A map registers while mounted, so a ⌖ only renders when something will pan. */
  addPanTarget: (key: string) => void;
  removePanTarget: (key: string) => void;
  /** A map's drawn pins, replacing what that map published before. */
  publishPins: (key: string, publisher: string, pins: PinBadges) => void;
  /** Withdraw a map's pins — it stopped drawing them, or unmounted. */
  clearPins: (key: string, publisher: string) => void;
}

export interface LinkBusState {
  hover: Record<string, string | null>;
  brush: Record<string, LinkBrush | null>;
  pan: Record<string, LinkPan | null>;
  panTargets: Record<string, number>;
  /** key → publishing map → its drawn pins. */
  pins: Record<string, Record<string, PinBadges>>;
  actions: LinkBusActions;
}

export type LinkBusStore = StoreApi<LinkBusState>;

/** A fresh, empty bus. */
export function createLinkBusStore(): LinkBusStore {
  let seq = 0;
  return createStore<LinkBusState>((set) => ({
    hover: {},
    brush: {},
    pan: {},
    panTargets: {},
    pins: {},
    actions: {
      setHover: (key, counterpartId) =>
        set((state) =>
          // Same value → the SAME state object, so no subscriber re-renders on a
          // pointer that moved within one card.
          (state.hover[key] ?? null) === counterpartId
            ? state
            : { hover: { ...state.hover, [key]: counterpartId } }
        ),
      setBrush: (key, brush) =>
        set((state) => {
          const current = state.brush[key] ?? null;
          const same =
            current === brush ||
            (current !== null &&
              brush !== null &&
              current.start === brush.start &&
              current.end === brush.end);
          return same ? state : { brush: { ...state.brush, [key]: brush } };
        }),
      requestPan: (key, counterpartId) => {
        seq += 1;
        set((state) => ({ pan: { ...state.pan, [key]: { counterpartId, seq } } }));
      },
      addPanTarget: (key) =>
        set((state) => ({
          panTargets: { ...state.panTargets, [key]: (state.panTargets[key] ?? 0) + 1 },
        })),
      removePanTarget: (key) =>
        set((state) => ({
          panTargets: {
            ...state.panTargets,
            [key]: Math.max(0, (state.panTargets[key] ?? 0) - 1),
          },
        })),
      publishPins: (key, publisher, pins) =>
        set((state) => {
          const current = state.pins[key]?.[publisher];
          // The same pins → the SAME state object: a map re-rendering on a hover must
          // not re-render every card that wears one of its numbers.
          if (current !== undefined && samePins(current, pins)) return state;
          return {
            pins: { ...state.pins, [key]: { ...(state.pins[key] ?? {}), [publisher]: pins } },
          };
        }),
      clearPins: (key, publisher) =>
        set((state) => {
          const current = state.pins[key];
          if (current === undefined || !(publisher in current)) return state;
          const rest = { ...current };
          delete rest[publisher];
          return { pins: { ...state.pins, [key]: rest } };
        }),
    },
  }));
}

function samePins(a: PinBadges, b: PinBadges): boolean {
  const ids = Object.keys(a);
  if (ids.length !== Object.keys(b).length) return false;
  return ids.every((id) => {
    const other = b[id];
    return other !== undefined && other.index === a[id].index && other.slot === a[id].slot;
  });
}

/**
 * The badge every map on one key agrees on for `counterpartId`, or `null` — no map
 * draws it, or two maps number it differently.
 */
export function agreedPinBadge(
  publishers: Readonly<Record<string, PinBadges>> | undefined,
  counterpartId: string
): PinBadge | null {
  let agreed: PinBadge | null = null;
  for (const pins of Object.values(publishers ?? {})) {
    const badge = pins[counterpartId];
    if (badge === undefined) continue;
    if (agreed === null) agreed = badge;
    else if (agreed.index !== badge.index || agreed.slot !== badge.slot) return null;
  }
  return agreed;
}

const NOOP = () => {};

/**
 * The bus a section reads OUTSIDE any provider (a unit test, a future embed): it never
 * changes, so publishing is a no-op and every subscription reads "nothing linked" —
 * the same inert-default posture `ViewSurfaceContext` takes.
 */
export const DETACHED_LINK_BUS: LinkBusStore = createStore<LinkBusState>(() => ({
  hover: {},
  brush: {},
  pan: {},
  panTargets: {},
  pins: {},
  actions: {
    setHover: NOOP,
    setBrush: NOOP,
    requestPan: NOOP,
    addPanTarget: NOOP,
    removePanTarget: NOOP,
    publishPins: NOOP,
    clearPins: NOOP,
  },
}));

/** The linking key: one `(relationshipType, direction)` pair. */
export function linkKeyOf(relationshipType: string, direction: 'incoming' | 'outgoing'): string {
  return `${relationshipType}:${direction}`;
}

/**
 * Whether a section joins the linked group. **Defaulted IN CODE**: the contract's
 * `default: true` is an annotation no validator applies, so an omitting section arrives
 * `undefined` and is linked; only an authored `false` opts out.
 */
export function isLinkingEnabled(section: ViewSectionDefinition): boolean {
  return section.linking !== false;
}

/**
 * The key a section publishes and subscribes on, or `null` — and `null` means the
 * section is OFF the bus entirely (neither publishes nor subscribes).
 *
 * Three ways to be off: `linking: false`; no relationship type (a section with no
 * profile is never on the bus); or a direction that is not yet DECIDED — publishing on
 * the placeholder `outgoing` while the catalog is in flight would talk to the wrong
 * group for one tick.
 */
export function sectionLinkKey(
  section: ViewSectionDefinition,
  relationshipType: string | null | undefined,
  direction: 'incoming' | 'outgoing',
  decided: boolean
): string | null {
  if (!isLinkingEnabled(section) || !decided) return null;
  const type = typeof relationshipType === 'string' ? relationshipType.trim() : '';
  if (type === '') return null;
  // A two-hop section's rows are the SECOND hop's counterparts, so it groups only with
  // sections reading the same two hops — never with a one-hop section on the first
  // type, whose ids are a different set of entities.
  const via = section.relationshipProfile?.via;
  const viaType = typeof via?.relationshipType === 'string' ? via.relationshipType.trim() : '';
  const key = linkKeyOf(type, direction);
  return viaType === '' ? key : `${key}>${viaType}:${via?.direction ?? 'outgoing'}`;
}
