/**
 * AnnotationOverlay — pure normalised-geometry projection.
 *
 * The overlay renders EXCLUSIVELY from normalised 0–1 geometry, projected
 * through the active viewer's `getContentRect()` / `fromNormalized()`. The
 * projection container is the content rect (media pixels, zoom applied,
 * letterbox excluded) — NEVER the DOM container. A resize re-projects the same
 * stored 0–1 values to fresh pixels without corrupting them.
 *
 * Pointer arbitration: when a tool is armed (`interactionMode ===
 * 'annotate'`) the overlay captures pointer events and draws; otherwise it is
 * `pointer-events: none` and the viewer owns pan/zoom/scrub. At gesture end the
 * pixel geometry is converted to normalised via `toNormalized` and handed to
 * `onCommitRegion` / `onCommitPin` (gesture-commit POST).
 */

import { extentRegion } from '../../utils/subjects';
import { useCallback, useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { PinNoteEditor } from './PinNoteEditor';
import type { Annotation, RegionBox } from '../../types/review';
import type { AnnotationTool } from '../../stores/workspaceStore';
import { projectRegion, regionFromPixels } from '../viewers/geometry';
import type { AssetViewerHandle, PixelPoint } from '../viewers/types';

/** A committed region gesture + which tool drew it. */
export interface RegionCommit {
  tool: Extract<AnnotationTool, 'rect' | 'circle' | 'arrow' | 'freehand'>;
  region: RegionBox;
}

interface AnnotationOverlayProps {
  /** The active viewer's imperative handle. */
  viewer: AssetViewerHandle | null;
  /** Armed tool, or `null` for inspect (overlay becomes click-through). */
  activeTool: AnnotationTool | null;
  /** Current drawing colour. */
  color: string;
  /** Annotations with 2-D regions to render (already filtered to this asset/frame). */
  annotations: Annotation[];
  /** Selected annotation id (highlighted). */
  selectedId?: string | null;
  /** Commit a rectangle/circle/arrow/freehand region gesture (normalised). */
  onCommitRegion?: (commit: RegionCommit) => void;
  /** Commit a single-point pin (normalised). */
  onCommitPin?: (point: { x: number; y: number }) => void;
  /** Select an existing annotation marker. */
  onSelect?: (annotationId: string) => void;
  /** Review id, for the inline note editor's saves. */
  reviewId?: string;
  /** Annotation whose note editor is open next to its marker, if any. */
  editingId?: string | null;
  /** Close the inline note editor. */
  onCloseEditor?: () => void;
}

const REGION_TOOLS: ReadonlySet<AnnotationTool> = new Set(['rect', 'circle', 'arrow', 'freehand']);

/** Region-draw drag state during a gesture (pixel space). */
interface DragState {
  start: PixelPoint;
  current: PixelPoint;
}

export function AnnotationOverlay({
  viewer,
  activeTool,
  color,
  annotations,
  selectedId,
  onCommitRegion,
  onCommitPin,
  onSelect,
  reviewId,
  editingId,
  onCloseEditor,
}: AnnotationOverlayProps) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [drag, setDrag] = useState<DragState | null>(null);
  // The overlay's own origin (px, viewport-relative) and the viewer content
  // rect — both re-read on any layout change so projection stays correct.
  const [overlayOrigin, setOverlayOrigin] = useState<PixelPoint>({ x: 0, y: 0 });
  const [overlaySize, setOverlaySize] = useState({ width: 0, height: 0 });
  const [rect, setRect] = useState<ReturnType<AssetViewerHandle['getContentRect']>>(null);

  const isAnnotating = activeTool !== null;

  const reproject = useCallback(() => {
    const root = rootRef.current;
    if (root) {
      const rb = root.getBoundingClientRect();
      setOverlayOrigin({ x: rb.left, y: rb.top });
      setOverlaySize({ width: rb.width, height: rb.height });
    }
    setRect(viewer?.getContentRect() ?? null);
  }, [viewer]);

  // Re-project on mount, on annotation changes, and on any layout change:
  // window resize, container resize, scroll (resize-safety) — plus any
  // content-rect change the viewer makes itself (zoom/pan transform, media
  // load, page render), which none of those DOM events report.
  useEffect(() => {
    reproject();
    const onChange = () => reproject();
    window.addEventListener('resize', onChange);
    window.addEventListener('scroll', onChange, true);
    const ro = new ResizeObserver(onChange);
    if (rootRef.current) ro.observe(rootRef.current);
    const unsubscribeViewer = viewer?.subscribeContentRect?.(onChange);
    return () => {
      window.removeEventListener('resize', onChange);
      window.removeEventListener('scroll', onChange, true);
      ro.disconnect();
      unsubscribeViewer?.();
    };
  }, [reproject, annotations, viewer]);

  const onPointerDown = useCallback(
    (e: React.PointerEvent) => {
      if (!isAnnotating || !viewer) return;
      const point = { x: e.clientX, y: e.clientY };
      if (activeTool === 'pin') {
        onCommitPin?.(viewer.toNormalized(point));
        return;
      }
      if (REGION_TOOLS.has(activeTool)) {
        setDrag({ start: point, current: point });
        (e.target as Element).setPointerCapture?.(e.pointerId);
      }
    },
    [activeTool, isAnnotating, viewer, onCommitPin]
  );

  const onPointerMove = useCallback((e: React.PointerEvent) => {
    setDrag((d) => (d ? { ...d, current: { x: e.clientX, y: e.clientY } } : d));
  }, []);

  const onPointerUp = useCallback(() => {
    if (drag && viewer && activeTool && REGION_TOOLS.has(activeTool)) {
      const contentRect = viewer.getContentRect();
      if (contentRect) {
        const region = regionFromPixels(contentRect, drag.start, drag.current);
        // Ignore accidental zero-area clicks.
        if (region.width > 0.001 && region.height > 0.001) {
          onCommitRegion?.({
            tool: activeTool as RegionCommit['tool'],
            region,
          });
        }
      }
    }
    setDrag(null);
  }, [drag, viewer, activeTool, onCommitRegion]);

  return (
    <div
      ref={rootRef}
      data-testid="annotation-overlay"
      className={clsx(
        'absolute inset-0',
        isAnnotating ? 'cursor-crosshair' : 'pointer-events-none'
      )}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
    >
      {/* Render committed region annotations from normalised geometry. */}
      {rect &&
        annotations
          .filter((a) => extentRegion(a.extent))
          .map((a) => {
            const box = projectRegion(rect, extentRegion(a.extent) as RegionBox);
            const selected = a.annotationId === selectedId;
            return (
              <button
                key={a.annotationId}
                type="button"
                onClick={() => onSelect?.(a.annotationId)}
                className={clsx(
                  'pointer-events-auto absolute rounded-sm border-2 transition-[filter]',
                  selected ? 'border-primary' : 'border-accent',
                  a.status === 'RESOLVED' && 'opacity-50'
                )}
                style={{
                  // Positioned relative to the overlay origin: the content rect's
                  // viewport offset minus the overlay's own viewport offset.
                  left: box.left + (rect.left - overlayOrigin.x),
                  top: box.top + (rect.top - overlayOrigin.y),
                  width: box.width,
                  height: box.height,
                  borderColor: selected ? undefined : color,
                }}
                aria-label={a.body || a.annotationId}
              />
            );
          })}

      {/* Inline note editor next to its marker (UX: the note is written where it points). */}
      {rect &&
        reviewId &&
        editingId &&
        (() => {
          const a = annotations.find((x) => x.annotationId === editingId);
          const region = a ? extentRegion(a.extent) : null;
          if (!a || !region) return null;
          const box = projectRegion(rect, region as RegionBox);
          return (
            <PinNoteEditor
              key={a.annotationId}
              reviewId={reviewId}
              annotation={a}
              anchor={{
                left: box.left + (rect.left - overlayOrigin.x),
                top: box.top + (rect.top - overlayOrigin.y),
                width: box.width,
                height: box.height,
              }}
              bounds={overlaySize}
              onClose={() => onCloseEditor?.()}
            />
          );
        })()}

      {/* Live drag preview (pixel space; not yet committed). */}
      {drag && rect && (
        <div
          className="pointer-events-none absolute rounded-sm border-2 border-dashed"
          style={{
            left: Math.min(drag.start.x, drag.current.x) - overlayOrigin.x,
            top: Math.min(drag.start.y, drag.current.y) - overlayOrigin.y,
            width: Math.abs(drag.current.x - drag.start.x),
            height: Math.abs(drag.current.y - drag.start.y),
            borderColor: color,
          }}
        />
      )}
    </div>
  );
}
