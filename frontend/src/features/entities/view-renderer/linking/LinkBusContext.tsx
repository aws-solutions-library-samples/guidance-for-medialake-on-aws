/**
 * `LinkBusProvider` and the hooks sections use to talk through the link bus.
 *
 * The store, its shape and the keying rules are in `linkBus.ts`; this module is the React
 * half: one store per page SCOPE, published through context, read through selector hooks
 * plus ONE actions hook (the frontend store rule — the raw store is never exported).
 *
 * `*Context.tsx` — the lint config turns `react-refresh/only-export-components` off for
 * this filename pattern, which is why the provider and its hooks share a module, exactly
 * as `ViewSurfaceContext.tsx` does.
 */

import { createContext, useContext, useEffect, useId, useState, type ReactNode } from 'react';
import { useStore } from 'zustand';
import {
  DETACHED_LINK_BUS,
  agreedPinBadge,
  createLinkBusStore,
  type LinkBusActions,
  type LinkBusStore,
  type LinkPan,
  type PinBadge,
  type PinBadges,
} from './linkBus';
import type { CategorySlot, LinkBrush } from './linkedRows';

const LinkBusContext = createContext<LinkBusStore>(DETACHED_LINK_BUS);

/**
 * Publish ONE link bus to everything rendered inside, reset whenever `scope` changes.
 *
 * `scope` is the page entity id. The route is not keyed on it, so navigating card →
 * counterpart re-renders this provider with a new scope rather than remounting it; the
 * store is swapped during that render (the "store information from previous renders"
 * pattern) so not one frame of the new page reads the old page's hover or brush — an
 * effect-driven reset would paint the stale state first and clear it after.
 */
export function LinkBusProvider({ scope, children }: { scope: string; children: ReactNode }) {
  const [held, setHeld] = useState(() => ({ scope, store: createLinkBusStore() }));
  let store = held.store;
  if (held.scope !== scope) {
    store = createLinkBusStore();
    setHeld({ scope, store });
  }
  return <LinkBusContext.Provider value={store}>{children}</LinkBusContext.Provider>;
}

function useLinkBusStore(): LinkBusStore {
  return useContext(LinkBusContext);
}

/** The counterpart hovered or focused in this linked group, or `null`. */
export function useLinkedHover(key: string | null): string | null {
  return useStore(useLinkBusStore(), (state) => (key === null ? null : (state.hover[key] ?? null)));
}

/** The period brush on this linked group, or `null`. */
export function useLinkedBrush(key: string | null): LinkBrush | null {
  return useStore(useLinkBusStore(), (state) => (key === null ? null : (state.brush[key] ?? null)));
}

/** The latest pan request on this linked group, or `null`. */
export function useLinkedPan(key: string | null): LinkPan | null {
  return useStore(useLinkBusStore(), (state) => (key === null ? null : (state.pan[key] ?? null)));
}

/** Whether a map is mounted and listening for pans on this linked group. */
export function useHasPanTarget(key: string | null): boolean {
  return useStore(useLinkBusStore(), (state) =>
    key === null ? false : (state.panTargets[key] ?? 0) > 0
  );
}

/** The bus's actions — the ONE actions hook. Inert outside a provider. */
export function useLinkBusActions(): LinkBusActions {
  return useStore(useLinkBusStore(), (state) => state.actions);
}

/**
 * Register the calling map as a pan target for `key` while it is mounted (and linked).
 * Off the bus (`key === null`) it registers nothing.
 */
export function useRegisterPanTarget(key: string | null): void {
  const { addPanTarget, removePanTarget } = useLinkBusActions();
  useEffect(() => {
    if (key === null) return undefined;
    addPanTarget(key);
    return () => removePanTarget(key);
  }, [key, addPanTarget, removePanTarget]);
}

/*
  Pins travel through the effect as one STRING, `id=index:slot|…` sorted by id: the
  badges record is rebuilt on every render, and depending on it would re-publish on
  every hover. Entity ids carry neither `=`, `:` nor `|`.
*/
function pinsSignature(pins: PinBadges): string {
  return Object.keys(pins)
    .sort()
    .map((id) => `${id}=${pins[id].index}:${pins[id].slot ?? ''}`)
    .join('|');
}

function badgeOfToken(token: string): PinBadge {
  const [index, slot] = token.split(':');
  return { index: Number(index), slot: slot === '' ? null : (Number(slot) as CategorySlot) };
}

function pinsOfSignature(signature: string): PinBadges {
  const pins: Record<string, PinBadge> = {};
  for (const entry of signature.split('|')) {
    const at = entry.indexOf('=');
    pins[entry.slice(0, at)] = badgeOfToken(entry.slice(at + 1));
  }
  return pins;
}

/**
 * Publish the pins the calling map DRAWS on `key` while it draws them, and withdraw them
 * when it stops (unmounts, loses its basemap, or clusters them). `null` or empty pins
 * publish nothing — a card must never wear a number no visible map shows.
 */
export function usePublishPinBadges(key: string | null, pins: PinBadges | null): void {
  const { publishPins, clearPins } = useLinkBusActions();
  const publisher = useId();
  const signature = pins === null ? '' : pinsSignature(pins);
  useEffect(() => {
    if (key === null || signature === '') return undefined;
    publishPins(key, publisher, pinsOfSignature(signature));
    return () => clearPins(key, publisher);
  }, [key, signature, publisher, publishPins, clearPins]);
}

/**
 * The pin number (and ring) a linked map draws for `counterpartId`, or `null` when no
 * map on `key` draws it — or two maps number it differently.
 */
export function useLinkedPinBadge(key: string | null, counterpartId: string): PinBadge | null {
  // A primitive token, so the subscription re-renders only when THIS badge changes.
  const token = useStore(useLinkBusStore(), (state) => {
    if (key === null) return '';
    const badge = agreedPinBadge(state.pins[key], counterpartId);
    return badge === null ? '' : `${badge.index}:${badge.slot ?? ''}`;
  });
  return token === '' ? null : badgeOfToken(token);
}

/** One section's view of the bus — everything `null` / inert when it is off the bus. */
export interface SectionLink {
  key: string | null;
  hover: string | null;
  brush: LinkBrush | null;
  publishHover: (counterpartId: string | null) => void;
  publishBrush: (brush: LinkBrush | null) => void;
  requestPan: (counterpartId: string) => void;
}

/**
 * The publish/subscribe pair a linked section needs, keyed by `sectionLinkKey`.
 *
 * `key === null` is the whole opt-out: the reads are `null` and the publishers do
 * nothing, so a `linking: false` section can neither move another section nor be moved
 * by one — without a branch at every call site.
 */
export function useSectionLink(key: string | null): SectionLink {
  const hover = useLinkedHover(key);
  const brush = useLinkedBrush(key);
  const actions = useLinkBusActions();
  return {
    key,
    hover,
    brush,
    publishHover: (counterpartId) => {
      if (key !== null) actions.setHover(key, counterpartId);
    },
    publishBrush: (next) => {
      if (key !== null) actions.setBrush(key, next);
    },
    requestPan: (counterpartId) => {
      if (key !== null) actions.requestPan(key, counterpartId);
    },
  };
}
