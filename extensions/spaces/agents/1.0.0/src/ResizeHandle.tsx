/**
 * The drag handle between two panels: a vertical `separator` that is also a focusable slider.
 * Drag with the pointer, or focus it and use the arrow keys (16 px, 48 with Shift), Home and End.
 * Double click puts the width back to its default.
 *
 * It fills the 8 px gap between the panels. `grows` says which way the dragged panel gets wider:
 * `right` for the sessions panel (its handle is on its right edge), `left` for the results panel.
 * `onChange(width, done)` is called on every move with `done` false, and once at the end of a
 * drag or on a key with `done` true, so the caller can keep the width only then.
 */
import { useRef, type KeyboardEvent, type PointerEvent } from 'react';
import { stepWidth } from './layoutPrefs';

interface Props {
  label: string;
  value: number;
  min: number;
  max: number;
  grows: 'right' | 'left';
  onChange: (width: number, done: boolean) => void;
  onReset: () => void;
}

export function ResizeHandle({ label, value, min, max, grows, onChange, onReset }: Props) {
  const drag = useRef<{ x: number; start: number; last: number } | null>(null);
  const sign = grows === 'right' ? 1 : -1;

  const move = (event: PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const next = Math.min(max, Math.max(min, Math.round(d.start + sign * (event.clientX - d.x))));
    d.last = next;
    onChange(next, false);
  };
  const end = () => {
    const d = drag.current;
    drag.current = null;
    if (d) onChange(d.last, true);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    // The panel grows toward `grows`: ArrowRight widens a right-growing panel, ArrowLeft a left-growing one.
    const key =
      grows === 'left' && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')
        ? event.key === 'ArrowLeft'
          ? 'ArrowRight'
          : 'ArrowLeft'
        : event.key;
    const next = stepWidth(value, key, event.shiftKey, min, max);
    if (next === null) return;
    event.preventDefault();
    if (next !== value) onChange(next, true);
  };

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={value}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      data-resize-handle=""
      onKeyDown={onKeyDown}
      onDoubleClick={onReset}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.currentTarget.setPointerCapture?.(event.pointerId);
        drag.current = { x: event.clientX, start: value, last: value };
      }}
      onPointerMove={move}
      onPointerUp={end}
      onPointerCancel={end}
      className="group relative w-2 shrink-0 cursor-col-resize touch-none outline-none"
    >
      <span
        aria-hidden="true"
        className="absolute inset-y-2 left-1/2 w-0.5 -translate-x-1/2 rounded-full bg-transparent transition-colors duration-150 group-hover:bg-[var(--color-primary)] group-focus-visible:bg-[var(--color-primary)] motion-reduce:transition-none"
      />
    </div>
  );
}
