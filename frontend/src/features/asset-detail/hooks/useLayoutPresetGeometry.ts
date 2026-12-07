/**
 * Keeps a fractional layout preset resolved against the live row width.
 *
 * The `metadata` preset asks for "a third of the row", but panels are sized in
 * pixels — so a third has to be recomputed whenever the row changes size, or the
 * preset would only be correct at the width it was picked at. This hook owns that
 * loop: observe the row, hand its width to the store, let the store decide
 * whether anything needs to move.
 *
 * Deliberately thin. It holds no state of its own, because the resolved width
 * must live in the store: it is persisted, it is what the panel renders from, and
 * a second copy here would be a second answer to "how wide is the panel".
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useAssetDetailActions, useLayoutPreset } from '../store/assetDetailStore';

export interface LayoutPresetGeometry {
  /** Attach to the layout row — this is the element that gets measured. */
  rowRef: (node: HTMLDivElement | null) => void;
  /**
   * Last measured row width in CSS px, 0 before the first measurement.
   *
   * State, not just a ref, because the caller derives *which preset is active*
   * from it: on a reload the geometry is restored from localStorage before the
   * row has been measured, and with a width of 0 a fractional preset cannot be
   * matched — the switcher highlighted nothing even though `metadata` was plainly
   * in effect. Publishing the width as state re-runs that derivation when the
   * first measurement lands. Updates are change-guarded, so a resize that lands
   * on the same integer width does not re-render.
   */
  rowWidth: number;
  /**
   * Read the current width imperatively.
   *
   * Used at click time by the switcher: the ref is always current, whereas
   * `rowWidth` is only as fresh as the last render.
   */
  getRowWidth: () => number;
}

export function useLayoutPresetGeometry(): LayoutPresetGeometry {
  const { reflowLayoutPreset } = useAssetDetailActions();
  const preset = useLayoutPreset();

  const nodeRef = useRef<HTMLDivElement | null>(null);
  const widthRef = useRef(0);
  const observerRef = useRef<ResizeObserver | null>(null);
  const [rowWidth, setRowWidth] = useState(0);

  const getRowWidth = useCallback(() => widthRef.current, []);

  const record = useCallback((width: number) => {
    if (width <= 0) return;
    widthRef.current = width;
    // Integer comparison: sub-pixel jitter from a fractional layout would
    // otherwise re-render on every observer frame.
    setRowWidth((previous) => (Math.round(previous) === Math.round(width) ? previous : width));
  }, []);

  const measure = useCallback(() => {
    const node = nodeRef.current;
    if (!node) return;
    const width = node.getBoundingClientRect().width;
    if (width <= 0) return;
    record(width);
    reflowLayoutPreset(width);
  }, [record, reflowLayoutPreset]);

  const rowRef = useCallback(
    (node: HTMLDivElement | null) => {
      observerRef.current?.disconnect();
      observerRef.current = null;
      nodeRef.current = node;
      if (!node) return;

      // Measure immediately so a preset picked before the observer fires (or on a
      // page that never resizes) still resolves.
      record(node.getBoundingClientRect().width);

      if (typeof ResizeObserver === 'undefined') return;
      const observer = new ResizeObserver(measure);
      observer.observe(node);
      observerRef.current = observer;
    },
    [measure, record]
  );

  // Re-resolve when the preset itself changes — picking `metadata` while the row
  // is already mounted has no resize to react to, so the width would otherwise
  // stay at whatever the previous preset left behind.
  useEffect(() => {
    if (widthRef.current > 0) reflowLayoutPreset(widthRef.current);
  }, [preset, reflowLayoutPreset]);

  useEffect(() => () => observerRef.current?.disconnect(), []);

  return { rowRef, rowWidth, getRowWidth };
}
