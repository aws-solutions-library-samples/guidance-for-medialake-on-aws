/**
 * DeletableEdge — default workflow edge: direction arrow + inline delete affordance.
 *
 * Renders the standard bezier connection, an arrowhead at the target end so the
 * direction of flow is readable without tracing the curve, and a small "×"
 * button at the edge midpoint. The button appears on hover OR while the edge is
 * selected, so a connection can be removed in one pass without first clicking to
 * select it. Selected edges can also be removed with the Delete / Backspace key.
 */

import { memo, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  useReactFlow,
  useStore,
  type EdgeProps,
} from '@xyflow/react';
import { X } from 'lucide-react';
import { clsx } from 'clsx';
import { useWorkflowStore } from '../store';
import { surfaceClasses } from '@/config/surface';
import { anchorAtPoint, overlayStyle } from '../utils/overlayAnchor';
import { useI18n } from '@/i18n';

/**
 * Width (flow units) of the invisible hit path that makes the edge hoverable
 * and clickable. Mirrors React Flow's own `interactionWidth` default — we render
 * this path ourselves (with `interactionWidth={0}` on BaseEdge, so there is
 * still exactly one hit target) purely to get mouse-enter/leave on the edge.
 * React Flow only exposes edge hover through the canvas-level
 * `onEdgeMouseEnter`/`onEdgeMouseLeave` props, and the "×" lives in the
 * `EdgeLabelRenderer` portal — outside the edge's own `<g>` — so neither a
 * canvas-level handler nor a `.react-flow__edge:hover` CSS rule can reach it.
 */
const EDGE_INTERACTION_WIDTH = 20;

/** Arrowhead size in flow units (so it stays constant across zoom levels). */
const ARROW_LENGTH = 10;
const ARROW_HALF_WIDTH = 4;

/**
 * Arrowhead with its tip at the local origin, pointing along +x, so a single
 * `translate(tip) rotate(angle)` places it. Drawn as a plain sibling `<path>`
 * rather than an SVG `<marker>` — see `useArrowGeometry` for why.
 */
const ARROW_PATH = `M 0 0 L ${-ARROW_LENGTH} ${-ARROW_HALF_WIDTH} L ${-ARROW_LENGTH} ${ARROW_HALF_WIDTH} Z`;

const SVG_NS = 'http://www.w3.org/2000/svg';

/**
 * Off-screen scratch path, created once, used only to measure edge geometry.
 *
 * Measuring the very same `d` string the edge renders means the arrow can never
 * disagree with the curve, and costs no divergence risk from re-deriving React
 * Flow's control points ourselves.
 */
let scratchPath: SVGPathElement | null = null;

function getScratchPath(): SVGPathElement | null {
  if (scratchPath) return scratchPath;
  if (typeof document === 'undefined') return null;
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('width', '0');
  svg.setAttribute('height', '0');
  svg.style.position = 'absolute';
  svg.style.overflow = 'hidden';
  svg.style.visibility = 'hidden';
  const path = document.createElementNS(SVG_NS, 'path');
  svg.appendChild(path);
  document.body.appendChild(svg);
  scratchPath = path;
  return scratchPath;
}

interface ArrowGeometry {
  /** `translate(tip) rotate(deg)` for the arrowhead. */
  transform: string;
  /** Dash pattern that draws the line only up to the arrowhead's base. */
  dash: string;
}

/**
 * Place the arrowhead ON the curve rather than on the curve's end tangent.
 *
 * An SVG `<marker>` with `orient="auto"` is rotated by the tangent at the end
 * vertex and then extends back along that straight tangent. For a bezier that is
 * only correct while the curve is near-straight where the arrow sits. React
 * Flow's `calculateControlOffset` returns `0.5 * dx` for a left-to-right edge
 * (the `curvature` option is inert there), so two nodes that are close
 * horizontally but offset vertically get a very short control leg and the curve
 * bends hard at the handle: the line's last 10 units climb steeply while the
 * arrow lies flat, and they visibly part company — ~3 units apart for a close,
 * offset pair and ~7 for a close, steep one, versus ~0.05 for a well-spaced row.
 *
 * So: take the tip and the point one arrow-length back **along the actual arc**,
 * aim the arrow down the chord between them, and dash the line so it stops at
 * that same base point. The line then ends exactly where the arrowhead begins at
 * any geometry, instead of running alongside it.
 */
function useArrowGeometry(edgePath: string, disabled: boolean): ArrowGeometry | null {
  return useMemo<ArrowGeometry | null>(() => {
    if (disabled) return null;
    const path = getScratchPath();
    // jsdom implements neither getTotalLength nor getPointAtLength; degrade to a
    // plain untrimmed line rather than throwing in tests.
    if (!path || typeof path.getTotalLength !== 'function') return null;
    try {
      path.setAttribute('d', edgePath);
      const total = path.getTotalLength();
      if (!Number.isFinite(total) || total <= ARROW_LENGTH) return null;
      const tip = path.getPointAtLength(total);
      const base = path.getPointAtLength(total - ARROW_LENGTH);
      const angle = (Math.atan2(tip.y - base.y, tip.x - base.x) * 180) / Math.PI;
      return {
        transform: `translate(${tip.x} ${tip.y}) rotate(${angle})`,
        dash: `${total - ARROW_LENGTH} ${ARROW_LENGTH}`,
      };
    } catch {
      return null;
    }
  }, [edgePath, disabled]);
}

export const DeletableEdge = memo(
  ({
    id,
    source,
    target,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    style,
    markerEnd,
    selected,
    deletable,
  }: EdgeProps) => {
    const { t } = useI18n(['workflows', 'common']);
    const { deleteElements, flowToScreenPosition } = useReactFlow();
    const [hovered, setHovered] = useState(false);
    // Tracks the canvas lock (WorkflowCanvas passes `elementsSelectable={!isLocked}`).
    // A locked canvas must not offer a one-hover delete.
    const elementsSelectable = useStore((state) => state.elementsSelectable);

    // The references the TARGET reads from the SOURCE: scan the target's own
    // parameter values for `{{nodes.<source alias>.output.…}}`. Read from the
    // store so it reflects edits made since the graph loaded.
    const crossing = useMemo(() => {
      const { nodes } = useWorkflowStore.getState();
      const sourceNode = nodes.find((n) => n.id === source);
      const targetNode = nodes.find((n) => n.id === target);
      if (!sourceNode || !targetNode) return [];
      const alias =
        (sourceNode.data as { alias?: string }).alias || sourceNode.data.label || sourceNode.id;
      const needle = `{{nodes.${alias}.output.`;
      const found = new Set<string>();
      const walk = (value: unknown) => {
        if (typeof value === 'string') {
          let from = value.indexOf(needle);
          while (from !== -1) {
            const close = value.indexOf('}}', from);
            if (close === -1) break;
            found.add(value.slice(from, close + 2));
            from = value.indexOf(needle, close);
          }
          return;
        }
        if (Array.isArray(value)) value.forEach(walk);
        else if (value && typeof value === 'object') Object.values(value).forEach(walk);
      };
      walk(targetNode.data.fieldValues ?? {});
      return [...found];
    }, [source, target]);

    const [edgePath, labelX, labelY] = getBezierPath({
      sourceX,
      sourceY,
      sourcePosition,
      targetX,
      targetY,
      targetPosition,
    });

    // The card is portalled to `body` (the edge-label layer React Flow gives us
    // is rendered BEFORE the nodes, so anything drawn in it sits behind every
    // node it overlaps). That means screen coordinates, not flow ones.
    const labelAnchor = () => {
      const point = flowToScreenPosition({ x: labelX, y: labelY });
      return anchorAtPoint(point.x, point.y);
    };

    // An explicit marker on the edge wins (a future data-driven arrow, e.g. a
    // distinct failure-branch head), and a caller-supplied dash pattern is left
    // exactly as asked for — in both cases we draw no arrow of our own rather
    // than fight over the same geometry.
    const arrow = useArrowGeometry(
      edgePath,
      Boolean(markerEnd) || style?.strokeDasharray !== undefined
    );

    const showDelete = (selected || hovered) && deletable !== false && elementsSelectable;

    return (
      <>
        <BaseEdge
          id={id}
          path={edgePath}
          markerEnd={markerEnd}
          style={arrow ? { ...style, strokeDasharray: arrow.dash } : style}
          interactionWidth={0}
        />
        {arrow && (
          // Sits inside this edge's <g>, so the hover/selected fill rules in
          // workflow-canvas.css reach it the same as the line itself.
          <path className="wf-edge-arrow" d={ARROW_PATH} transform={arrow.transform} />
        )}
        <path
          d={edgePath}
          fill="none"
          strokeOpacity={0}
          strokeWidth={EDGE_INTERACTION_WIDTH}
          className="react-flow__edge-interaction"
          onMouseEnter={() => setHovered(true)}
          onMouseLeave={() => setHovered(false)}
        />
        <EdgeLabelRenderer>
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              void deleteElements({ edges: [{ id }] });
            }}
            // The hit path is 20 units wide but the button is 20px across, so
            // its corners can fall outside the band. Holding the hover state
            // while the pointer is on the button keeps it from vanishing out
            // from under the click.
            onMouseEnter={() => setHovered(true)}
            onMouseLeave={() => setHovered(false)}
            aria-label={t('CANVAS.DELETE_CONNECTION')}
            title={t('CANVAS.DELETE_CONNECTION')}
            // Hidden state is opacity-only (so it can fade), which would
            // otherwise leave an invisible button in the tab order.
            aria-hidden={!showDelete}
            tabIndex={showDelete ? 0 : -1}
            className={clsx(
              'nodrag nopan absolute flex h-5 w-5 items-center justify-center rounded-full',
              'border bg-[var(--surface-bg)] shadow-sm transition-opacity duration-150',
              'border-[var(--surface-border)] text-wf-text-muted hover:border-danger hover:text-danger',
              showDelete ? 'opacity-100' : 'opacity-0'
            )}
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              pointerEvents: showDelete ? 'all' : 'none',
            }}
          >
            <X className="h-3 w-3" />
          </button>

          {/* What actually crosses this connection.
              An edge is control flow — "run the target after the source" — while
              the DATA the target reads is whichever `{{nodes.<alias>.output.…}}`
              references sit in its parameters. That is the single most
              misunderstood thing about the canvas, and it was invisible. On hover
              the edge now lists the references the target reads from this source,
              or says plainly that it reads nothing. */}
          {showDelete &&
            createPortal(
              <div
                className={clsx(
                  surfaceClasses('overlay', { rounded: 'lg' }),
                  'nodrag nopan pointer-events-none w-64 p-2 z-floating'
                )}
                style={overlayStyle(labelAnchor(), 'above')}
              >
                <div className="text-[10px] font-medium uppercase tracking-wide text-text-tertiary">
                  {crossing.length > 0 ? t('CANVAS.EDGE_CARRIES') : ''}
                </div>
                {crossing.length === 0 ? (
                  <p className="text-[11px] leading-snug text-text-secondary">
                    {t('CANVAS.EDGE_CARRIES_NONE')}
                  </p>
                ) : (
                  <ul className="mt-0.5 space-y-0.5">
                    {crossing.slice(0, 6).map((ref) => (
                      <li key={ref} className="truncate font-mono text-[10px] text-text">
                        {ref}
                      </li>
                    ))}
                    {crossing.length > 6 && (
                      <li className="text-[10px] text-text-tertiary">
                        {t('CANVAS.PORT_FIELDS_MORE', { count: crossing.length - 6 })}
                      </li>
                    )}
                  </ul>
                )}
              </div>,
              document.body
            )}
        </EdgeLabelRenderer>
      </>
    );
  }
);

DeletableEdge.displayName = 'DeletableEdge';

export default DeletableEdge;
