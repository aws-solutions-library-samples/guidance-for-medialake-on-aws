/**
 * useTimeBrush — drag across a time chart to select a range.
 *
 * Shared by the band timeline and the line charts so both zoom the same way.
 *
 * **A click is still a click.** The band timeline's segments drill into a service on
 * click, so the brush must not swallow that. A press only becomes a drag once the
 * pointer has moved {@link DRAG_THRESHOLD_PX}; below that, nothing is captured and the
 * click reaches the segment as before. Once it is a drag the pointer is captured on
 * the container — so the drag survives leaving the chart — and the click that the
 * browser dispatches on release is swallowed, so finishing a drag over a segment does
 * not also navigate.
 *
 * Escape during a drag cancels it. The keyboard alternative to dragging is the zoom
 * controls the page renders alongside (zoom in / out, earlier / later, reset); a
 * drag is a pointer gesture and is not the only way to reach any range.
 */

import { useCallback, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent, PointerEvent } from 'react';

/** Movement before a press counts as a drag rather than a click. */
export const DRAG_THRESHOLD_PX = 5;

export interface TimeBrushOptions {
  /** Left edge of the plot area inside the container, in px (the chart margin). */
  plotLeft: number;
  /** Width of the plot area, in px. */
  plotWidth: number;
  /** Maps a plot-relative x back to a time. */
  invert: (x: number) => Date;
  /** Called with the selected range. Absent disables the brush entirely. */
  onBrush?: (start: Date, end: Date) => void;
}

export interface TimeBrushSelection {
  /** Plot-relative pixel bounds, ordered. */
  x0: number;
  x1: number;
}

export function useTimeBrush({ plotLeft, plotWidth, invert, onBrush }: TimeBrushOptions) {
  const origin = useRef<{ id: number; x: number; left: number } | null>(null);
  const dragging = useRef(false);
  const swallowClick = useRef(false);
  const [selection, setSelection] = useState<TimeBrushSelection | null>(null);

  const clamp = useCallback((x: number) => Math.min(plotWidth, Math.max(0, x)), [plotWidth]);

  const reset = useCallback(() => {
    origin.current = null;
    dragging.current = false;
    setSelection(null);
  }, []);

  const onPointerDown = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      if (!onBrush || !event.isPrimary || event.button !== 0) return;
      const left = event.currentTarget.getBoundingClientRect().left + plotLeft;
      origin.current = { id: event.pointerId, x: clamp(event.clientX - left), left };
      dragging.current = false;
    },
    [onBrush, plotLeft, clamp]
  );

  const onPointerMove = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      const start = origin.current;
      if (!start || event.pointerId !== start.id) return;
      const x = clamp(event.clientX - start.left);
      if (!dragging.current) {
        if (Math.abs(x - start.x) < DRAG_THRESHOLD_PX) return;
        dragging.current = true;
        // Captured only now: capturing on press would retarget the click of a plain
        // tap away from the segment underneath it.
        event.currentTarget.setPointerCapture?.(event.pointerId);
      }
      setSelection({ x0: Math.min(start.x, x), x1: Math.max(start.x, x) });
    },
    [clamp]
  );

  const finish = useCallback(
    (event: PointerEvent<HTMLElement>, commit: boolean) => {
      const start = origin.current;
      if (!start || event.pointerId !== start.id) return;
      if (dragging.current) {
        swallowClick.current = true;
        if (commit && onBrush) {
          const x = clamp(event.clientX - start.left);
          const x0 = Math.min(start.x, x);
          const x1 = Math.max(start.x, x);
          if (x1 - x0 >= DRAG_THRESHOLD_PX) onBrush(invert(x0), invert(x1));
        }
        event.currentTarget.releasePointerCapture?.(event.pointerId);
      }
      reset();
    },
    [clamp, invert, onBrush, reset]
  );

  const onPointerUp = useCallback(
    (event: PointerEvent<HTMLElement>) => finish(event, true),
    [finish]
  );
  const onPointerCancel = useCallback(
    (event: PointerEvent<HTMLElement>) => finish(event, false),
    [finish]
  );

  const onClickCapture = useCallback((event: MouseEvent<HTMLElement>) => {
    if (!swallowClick.current) return;
    swallowClick.current = false;
    event.stopPropagation();
    event.preventDefault();
  }, []);

  const onKeyDown = useCallback(
    (event: KeyboardEvent<HTMLElement>) => {
      if (event.key === 'Escape' && dragging.current) {
        swallowClick.current = true;
        reset();
      }
    },
    [reset]
  );

  const enabled = Boolean(onBrush);
  return {
    selection,
    handlers: enabled
      ? { onPointerDown, onPointerMove, onPointerUp, onPointerCancel, onClickCapture, onKeyDown }
      : {},
    /** Lets a vertical touch-scroll through while a horizontal drag brushes. */
    style: enabled
      ? ({ touchAction: 'pan-y', userSelect: selection ? 'none' : undefined } as const)
      : undefined,
  };
}
