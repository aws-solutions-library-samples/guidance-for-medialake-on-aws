/**
 * CropOverlay — the ratio-locked crop box drawn over the video picture.
 *
 * Geometry lives in SOURCE pixels (what MediaConvert crops); this component only projects
 * it onto the picture's on-screen rectangle, found by fitting the source shape into the
 * player box (the same letterbox rule as the review overlay's `containRect`). A resize or
 * fullscreen therefore re-projects the same box without changing it.
 *
 * Pointer arbitration: only the box and its handles take pointer events, so the rest of
 * the player — scrubbing, the control bar — keeps working underneath. Keyboard: the box is
 * a focusable control; arrows move it 2 px (Shift: 20 px), `[` and `]` shrink and grow it
 * around its centre. Every keyboard action has a toolbar button too.
 */
import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent } from 'react';
import { clsx } from 'clsx';

import { containRect } from '@/features/review/components/viewers/geometry';

import {
  clampBox,
  moveBox,
  resizeBox,
  type CropBox,
  type RatioSpec,
  type SourceSize,
} from './cropPlanModel';

export interface CropOverlayProps {
  box: CropBox;
  source: SourceSize;
  ratio: RatioSpec;
  /** Called while dragging (live) and on keyboard changes. */
  onChange: (box: CropBox) => void;
  /** Fully black outside the box, to judge the framing as it will render. */
  preview?: boolean;
  /** Read-only: no handles, no pointer capture (approved version, review). */
  readOnly?: boolean;
  label: string;
}

type Drag =
  | { mode: 'move'; startX: number; startY: number; box: CropBox }
  | { mode: 'resize'; corner: 'nw' | 'ne' | 'sw' | 'se'; startX: number; box: CropBox };

const NUDGE_PX = 2;
const NUDGE_FAST_PX = 20;
const RESIZE_STEP = 0.04;

function useContainerSize() {
  const ref = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize((s) => (s.width === width && s.height === height ? s : { width, height }));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, size] as const;
}

export function CropOverlay({
  box,
  source,
  ratio,
  onChange,
  preview = false,
  readOnly = false,
  label,
}: CropOverlayProps) {
  const [containerRef, container] = useContainerSize();
  const [drag, setDrag] = useState<Drag | null>(null);
  const picture = containRect(container.width, container.height, source.width, source.height);
  const scale = source.width > 0 ? picture.width / source.width : 0;

  // Keep the latest box for the window-level drag handlers without re-binding them.
  const boxRef = useRef(box);
  useEffect(() => {
    boxRef.current = box;
  }, [box]);

  const onPointerDown = (event: PointerEvent, next: Drag) => {
    if (readOnly || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    (event.target as Element).setPointerCapture?.(event.pointerId);
    setDrag(next);
  };

  const onPointerMove = (event: PointerEvent) => {
    if (!drag || scale <= 0) return;
    if (drag.mode === 'move') {
      const dx = (event.clientX - drag.startX) / scale;
      const dy = (event.clientY - drag.startY) / scale;
      onChange(moveBox(drag.box, dx, dy, source));
      return;
    }
    // Corner resize: the box grows or shrinks around its centre, so the ratio and the
    // centre hold; dragging a right corner right (or a left corner left) grows it.
    const dx = (event.clientX - drag.startX) / scale;
    const grow = drag.corner === 'ne' || drag.corner === 'se' ? dx : -dx;
    onChange(resizeBox(drag.box, drag.box.width + 2 * grow, ratio, source));
  };

  const endDrag = () => setDrag(null);

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (readOnly) return;
    const step = event.shiftKey ? NUDGE_FAST_PX : NUDGE_PX;
    const current = boxRef.current;
    let next: CropBox;
    switch (event.key) {
      case 'ArrowLeft':
        next = moveBox(current, -step, 0, source);
        break;
      case 'ArrowRight':
        next = moveBox(current, step, 0, source);
        break;
      case 'ArrowUp':
        next = moveBox(current, 0, -step, source);
        break;
      case 'ArrowDown':
        next = moveBox(current, 0, step, source);
        break;
      case '[':
        next = resizeBox(current, current.width * (1 - RESIZE_STEP), ratio, source);
        break;
      case ']':
        next = resizeBox(current, current.width * (1 + RESIZE_STEP), ratio, source);
        break;
      default:
        return;
    }
    event.preventDefault();
    event.stopPropagation();
    onChange(next);
  };

  const shown = clampBox(box, source);
  const left = picture.left + shown.x * scale;
  const top = picture.top + shown.y * scale;
  const width = shown.width * scale;
  const height = shown.height * scale;
  const maskClass = preview ? 'bg-black' : 'bg-black/70';

  return (
    <div
      ref={containerRef}
      className="pointer-events-none absolute inset-0 z-10 overflow-hidden"
      data-testid="crop-overlay"
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
    >
      {scale > 0 ? (
        <>
          {/* The mask: four bands around the box, inside the picture only. */}
          <div
            className={clsx('absolute', maskClass)}
            style={{
              left: picture.left,
              top: picture.top,
              width: picture.width,
              height: top - picture.top,
            }}
          />
          <div
            className={clsx('absolute', maskClass)}
            style={{
              left: picture.left,
              top: top + height,
              width: picture.width,
              height: picture.top + picture.height - (top + height),
            }}
          />
          <div
            className={clsx('absolute', maskClass)}
            style={{ left: picture.left, top, width: left - picture.left, height }}
          />
          <div
            className={clsx('absolute', maskClass)}
            style={{
              left: left + width,
              top,
              width: picture.left + picture.width - (left + width),
              height,
            }}
          />
          <div
            role="slider"
            tabIndex={readOnly ? -1 : 0}
            aria-label={label}
            aria-readonly={readOnly}
            aria-valuetext={`x ${shown.x}, y ${shown.y}, ${shown.width} by ${shown.height} pixels`}
            className={clsx(
              'absolute border-2 outline-none focus-visible:ring-2 focus-visible:ring-white',
              readOnly ? 'border-white/70' : 'pointer-events-auto cursor-move border-amber-400',
              drag ? 'border-amber-300' : null
            )}
            style={{ left, top, width, height }}
            data-testid="crop-box"
            onKeyDown={onKeyDown}
            onPointerDown={(e) =>
              onPointerDown(e, { mode: 'move', startX: e.clientX, startY: e.clientY, box: shown })
            }
          >
            {/* Rule of thirds, the guide editors use to place a subject. */}
            <div className="pointer-events-none absolute inset-0 grid grid-cols-3 grid-rows-3">
              {Array.from({ length: 9 }, (_, i) => (
                <div key={i} className="border border-white/15" />
              ))}
            </div>
            {readOnly
              ? null
              : (['nw', 'ne', 'sw', 'se'] as const).map((corner) => (
                  <div
                    key={corner}
                    aria-hidden="true"
                    data-testid={`crop-handle-${corner}`}
                    className={clsx(
                      'absolute h-3 w-3 rounded-sm border border-black bg-amber-400',
                      corner === 'nw' && '-left-1.5 -top-1.5 cursor-nwse-resize',
                      corner === 'ne' && '-right-1.5 -top-1.5 cursor-nesw-resize',
                      corner === 'sw' && '-bottom-1.5 -left-1.5 cursor-nesw-resize',
                      corner === 'se' && '-bottom-1.5 -right-1.5 cursor-nwse-resize'
                    )}
                    onPointerDown={(e) =>
                      onPointerDown(e, { mode: 'resize', corner, startX: e.clientX, box: shown })
                    }
                  />
                ))}
          </div>
        </>
      ) : null}
    </div>
  );
}
