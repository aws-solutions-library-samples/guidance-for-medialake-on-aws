/**
 * Multi-select state for an asset section (`selection` placement).
 *
 * Shared by `asset-table` and `asset-gallery` — the two components `ComponentContract` marks
 * `is_asset`, which is the exact set `selection` slots are legal on (ENTITYVIEW-017). One hook
 * rather than two copies, because both invariants below are the kind that drift silently in a
 * second implementation and neither is obvious from the outside.
 *
 * ## Invariant 1 — a selection may not outlive its rows
 *
 * A filter change, a page turn or an expand replaces the row set. Ids no longer on screen must
 * not be launchable: a payload naming assets the reader can no longer see is the classic
 * hidden-selection bug, and it is worse here than in an ordinary table because the ids are
 * handed to a pipeline that will act on them.
 *
 * ## Invariant 2 — no offered action means no selection
 *
 * When the server offers no `selection` slot the checkbox column does not render, so a
 * lingering selection would be invisible AND unreachable. This matters on a republish or a
 * workflow deletion, where the offer disappears under a reader who had already ticked rows.
 *
 * ## Both invariants are DERIVED, not corrected
 *
 * The first cut held them with two `useEffect`s that called `setSelected` to fix up state that
 * had already rendered wrong. That is a cascading render (the repo's
 * `react-hooks` config errors on it), and it is also the weaker construction: an effect fires
 * on a TRANSITION, so a `toggle` while already disabled slipped through it entirely.
 *
 * So the raw ticks live in state and the EXPOSED selection is derived: filtered to the visible
 * rows, and empty while disabled. Neither invariant can be violated for even one render,
 * because there is no render in which the wrong value exists.
 *
 * One consequence worth stating: a tick survives the offer disappearing and REAPPEARS if it
 * comes back. That is deliberate and it is safe — while the offer is gone the derived
 * selection is empty, so nothing can be launched, and when the column returns the tick is
 * visible again rather than silently discarded. Losing a reader's work to somebody else's
 * republish would be the worse behaviour.
 *
 * `.ts`, not `.tsx`: state and callbacks only.
 */

import { useCallback, useMemo, useState } from 'react';

export interface SectionSelection {
  /** The launchable ids: ticked AND still on screen AND offered. Tick order. */
  selected: readonly string[];
  isSelected: (id: string) => boolean;
  toggle: (id: string, next: boolean) => void;
  clear: () => void;
  /** Whether the selection surface should render at all. */
  isEnabled: boolean;
}

export function useSectionSelection(
  /** The ids currently rendered, in render order. */
  visibleIds: readonly string[],
  /** Whether the server offered any `selection` slot for this section. */
  isEnabled: boolean
): SectionSelection {
  const [ticked, setTicked] = useState<readonly string[]>([]);

  /*
    Joined into a primitive so the derivation depends on the CONTENT of the row set, not on the
    array identity. `useAssetSection` returns a fresh array every render, so memoising on the
    array itself would recompute — and hand every consumer a new `selected` reference — on
    every render.
  */
  const visibleKey = useMemo(() => visibleIds.join('\u0000'), [visibleIds]);

  /*
    Built from the ARRAY, keyed on the joined string.

    Splitting `visibleKey` back apart would have been one line shorter and wrong: an id
    containing the joiner would split into two, so the composite id would never be found and a
    legitimate selection would be silently pruned. The join is a CHANGE DETECTOR, never a
    serialization format — the difference is invisible until the day an id contains the
    separator, which is exactly the kind of bug that ships.

    `visibleIds` is deliberately absent from the deps: `visibleKey` is a total function of its
    contents, so depending on the key IS depending on the contents, and depending on the array
    as well would defeat the whole point of computing the key.
  */
  const visibleSet = useMemo(
    () => new Set(visibleIds),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [visibleKey]
  );

  const selected = useMemo(
    () => (isEnabled ? ticked.filter((id) => visibleSet.has(id)) : []),
    // The memo IS the stability guarantee: unchanged deps return the cached array, so a
    // consumer memoising on `selected` does not re-run for a render that changed nothing.
    //
    // An earlier version added `kept.length === ticked.length ? ticked : kept` on top, to
    // "return the same array when nothing was pruned". That branch is unobservable — when the
    // deps are unchanged the memo never runs, and when they change a fresh array is correct —
    // and the mutation pass proved it: no test could tell its removal from its presence.
    [ticked, visibleSet, isEnabled]
  );

  const isSelected = useCallback((id: string) => selected.includes(id), [selected]);

  const toggle = useCallback(
    (id: string, next: boolean) => {
      // No control exists to call this while disabled, and it is still refused: the guard
      // makes the invariant a property of the hook rather than of its current callers.
      if (!isEnabled) return;
      setTicked((prior) => {
        if (next) return prior.includes(id) ? prior : [...prior, id];
        return prior.filter((existing) => existing !== id);
      });
    },
    [isEnabled]
  );

  const clear = useCallback(() => setTicked([]), []);

  return { selected, isSelected, toggle, clear, isEnabled };
}
