/**
 * The neighbourhood drawn as an SVG — hand-rolled, no graph library.
 *
 * Paint and vocabulary are INJECTED (`paintNode`, `nodeSublabel`, `labels`) so this file
 * knows about circles and lines and nothing about entity types, media types or identity
 * catalogs.
 *
 * ## `role="group"`, NOT `role="img"`
 *
 * `img` maps to a LEAF: user agents prune the subtree, so every node's `aria-label` is
 * dropped — while `tabIndex` survives, because focusability is a DOM concern that ARIA
 * cannot prune. The canvas is then one unnamed tab stop per node, and graph is the
 * default mode, so that is what a screen-reader user meets FIRST. (Asset detail's copy of
 * this canvas still carries the `img` version of this bug; it is fixed here once, for
 * both.)
 *
 * `group` is a container role, so the node buttons and their names are exposed. Not
 * `aria-hidden` on the whole canvas either: that would strip keyboard activation from a
 * sighted keyboard-only reader, trading one WCAG failure for another.
 *
 * ## Zoom and pan are a READING aid, and the list is the other one
 *
 * A 44-node neighbourhood does not fit a page-width box at a legible size, and the fix is
 * not a smaller font. Zoom buttons, drag-to-pan and modifier+wheel let a reader take the
 * canvas apart; the list mode remains for the reader who cannot.
 *
 * Wheel zoom requires ctrl/⌘ deliberately. A bare wheel over an INLINE canvas would eat
 * the page scroll — the reader who meant to scroll past the graph would instead zoom it —
 * and ctrl+wheel is also what a trackpad pinch sends, so the natural gesture works. The
 * listener is attached through a ref rather than `onWheel` because React's synthetic wheel
 * listener is passive, and a passive listener cannot `preventDefault` the browser's own
 * zoom.
 *
 * ## Edge labels are shown when they can be READ
 *
 * Every edge labelled at once is not information, it is texture: 58 monospace strings
 * over 44 nodes obscure the graph they describe. So labels render while the graph is
 * small enough for all of them, and otherwise on DEMAND — hovering or focusing a node
 * labels that node's own edges and dims the rest. The reader gets the specific answer
 * they pointed at instead of every answer at once.
 *
 * ## The `+N` truncation chip is COUNT-ONLY, by decision
 *
 * A chip that looks pressable and does nothing is worse than a chip that only counts:
 * there is no cursor for one node's next edge page yet, so the chip is a `<g>`, not a
 * button, with no pointer affordance and no hover — and the legend says so.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Maximize2, Minus, Plus } from 'lucide-react';

import { Button } from '@/shared/components/ui/primitives';

import type { PositionedNode } from './graphLayout';
import {
  TRUNCATION_CHIP_RADIUS,
  edgeLabel,
  edgeLabelPosition,
  isTimeAnchored,
} from './graphLayout';
import type { GraphSurfaceLabels } from './labels';
import type { GraphEdge, GraphNode, GraphNodePaint, GraphViewport } from './types';

/** Beyond this many edges, labels appear on demand rather than all at once. */
const EDGE_LABEL_BUDGET = 18;

/**
 * How far a non-incident edge recedes while a node is hovered or focused.
 *
 * An OPACITY rather than a colour, and not a theme token: this is an interaction state
 * that means the same thing in every theme, and expressing it as a second set of stroke
 * colours would need one per theme to stay in step with `--ev-graph-edge`.
 *
 * Only EDGES recede. Fading the nodes too was the first cut and it was wrong: a node is a
 * button with an accessible name and a visible label, so dimming it to a quarter drops
 * real text under its contrast floor (WCAG 1.4.3) for as long as the pointer rests
 * elsewhere. Edges are `aria-hidden` decoration, and thickening the incident ones plus
 * labelling them already answers "which of these belong to this node".
 */
const EDGE_RECEDED_OPACITY = 0.15;

/** Stroke weights for an edge, plain and highlighted. */
const EDGE_STROKE = 1.2;
const EDGE_STROKE_HIGHLIGHTED = 2;

/** The leader line from a node to its `+N` chip — subordinate to real edges. */
const CHIP_LEADER_OPACITY = 0.5;

/** Longest node title drawn before it is clipped with an ellipsis. */
const TITLE_BUDGET = 22;

/**
 * Type sizes for SVG text, in user units.
 *
 * SVG `font-size` is an attribute in the viewBox coordinate space, so the Tailwind type
 * scale cannot apply to it — these are the numbers that scale's micro tiers resolve to
 * (`micro-1` 9.5px, `micro-3` 7.5px), named here so the correspondence is deliberate
 * rather than a coincidence that drifts the next time the scale moves.
 */
const NODE_TITLE_SIZE = 9.5;
const META_SIZE = 7.5;

const MIN_SCALE = 0.35;
const MAX_SCALE = 4;
const SCALE_STEP = 1.3;

/** A title that fits the space a node has. The full text stays in the a11y name. */
function clip(text: string, budget = TITLE_BUDGET): string {
  return text.length > budget ? `${text.slice(0, budget - 1)}…` : text;
}

export interface GraphCanvasProps {
  positioned: readonly PositionedNode[];
  edges: readonly GraphEdge[];
  labels: GraphSurfaceLabels;
  viewport: GraphViewport;
  /** Tailwind height for the rendered box. The viewBox scales into it. */
  className?: string;
  /** How to paint one node. The focus is usually larger and filled differently. */
  paintNode: (node: GraphNode, isFocus: boolean) => GraphNodePaint;
  /** The small second line under a node — a humanized type, typically. */
  nodeSublabel: (node: GraphNode) => string;
  onOpenNode: (node: GraphNode) => void;
}

export function GraphCanvas({
  positioned,
  edges,
  labels,
  viewport,
  className = 'h-[560px] w-full',
  paintNode,
  nodeSublabel,
  onOpenNode,
}: GraphCanvasProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [scale, setScale] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [hovered, setHovered] = useState<string | null>(null);
  const drag = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    from: { x: number; y: number };
  } | null>(null);

  const byId = useMemo(() => new Map(positioned.map((node) => [node.id, node])), [positioned]);

  /** Which edges touch `hovered`. */
  const highlight = useMemo(() => {
    if (hovered === null) return null;
    const incident = new Set<string>();
    for (const edge of edges) {
      if (edge.source === hovered || edge.target === hovered) incident.add(edge.id);
    }
    return { incident };
  }, [hovered, edges]);

  const showAllEdgeLabels = edges.length <= EDGE_LABEL_BUDGET;

  /** Zoom about a fixed point in viewBox coordinates, so nothing jumps. */
  const zoomAbout = useCallback((factor: number, originX: number, originY: number) => {
    setScale((current) => {
      const next = Math.min(MAX_SCALE, Math.max(MIN_SCALE, current * factor));
      if (next === current) return current;
      setPan((currentPan) => ({
        x: originX - ((originX - currentPan.x) * next) / current,
        y: originY - ((originY - currentPan.y) * next) / current,
      }));
      return next;
    });
  }, []);

  const zoomCentre = (factor: number) => zoomAbout(factor, viewport.width / 2, viewport.height / 2);

  const reset = () => {
    setScale(1);
    setPan({ x: 0, y: 0 });
  };

  /*
    A NON-PASSIVE wheel listener, attached by hand. React's synthetic `onWheel` is
    registered passively at the root, so calling `preventDefault` there is ignored with a
    console warning and the browser zooms the whole page instead of the graph.
  */
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onWheel = (event: WheelEvent) => {
      // Only the deliberate gesture: ctrl/⌘+wheel, which is also a trackpad pinch.
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      const rect = svg.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) return;
      const originX = ((event.clientX - rect.left) / rect.width) * viewport.width;
      const originY = ((event.clientY - rect.top) / rect.height) * viewport.height;
      zoomAbout(event.deltaY < 0 ? SCALE_STEP : 1 / SCALE_STEP, originX, originY);
    };
    svg.addEventListener('wheel', onWheel, { passive: false });
    return () => svg.removeEventListener('wheel', onWheel);
  }, [viewport.width, viewport.height, zoomAbout]);

  /** Drag on the BACKGROUND pans. A drag starting on a node is the node's business. */
  const startPan = (event: React.PointerEvent<SVGRectElement>) => {
    drag.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      from: pan,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const movePan = (event: React.PointerEvent<SVGRectElement>) => {
    const active = drag.current;
    const svg = svgRef.current;
    if (!active || active.pointerId !== event.pointerId || !svg) return;
    const rect = svg.getBoundingClientRect();
    if (rect.width === 0) return;
    // Screen pixels to viewBox units, or the graph would slide faster than the cursor.
    const ratio = viewport.width / rect.width;
    setPan({
      x: active.from.x + (event.clientX - active.startX) * ratio,
      y: active.from.y + (event.clientY - active.startY) * ratio,
    });
  };

  const endPan = (event: React.PointerEvent<SVGRectElement>) => {
    if (drag.current?.pointerId === event.pointerId) drag.current = null;
  };

  return (
    <div className="relative">
      {/* Controls sit OUTSIDE the svg: real buttons, in the tab order, with names — the
          canvas itself is not keyboard-zoomable and should not pretend to be. */}
      <div
        className="absolute right-2 top-2 z-10 flex items-center gap-1 rounded-md border border-surface-border bg-surface-raised-bg p-0.5"
        data-testid="graph-zoom-controls"
      >
        <Button
          variant="ghost"
          size="sm"
          onPress={() => zoomCentre(SCALE_STEP)}
          aria-label={labels.zoomIn}
          data-testid="graph-zoom-in"
          className="size-6 min-w-0"
          style={{ padding: 0 }}
        >
          <Plus aria-hidden="true" className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => zoomCentre(1 / SCALE_STEP)}
          aria-label={labels.zoomOut}
          data-testid="graph-zoom-out"
          className="size-6 min-w-0"
          style={{ padding: 0 }}
        >
          <Minus aria-hidden="true" className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onPress={reset}
          aria-label={labels.zoomReset}
          data-testid="graph-zoom-reset"
          className="size-6 min-w-0"
          style={{ padding: 0 }}
        >
          <Maximize2 aria-hidden="true" className="size-3.5" />
        </Button>
        <span
          className="px-1 font-mono text-micro-1 text-ev-micro-muted"
          data-testid="graph-zoom-level"
        >
          {Math.round(scale * 100)}%
        </span>
      </div>

      <svg
        ref={svgRef}
        viewBox={`0 0 ${viewport.width} ${viewport.height}`}
        className={className}
        role="group"
        aria-label={labels.canvasLabel}
        data-testid="graph-canvas"
        data-scale={scale}
      >
        {/*
          The pan surface. A transparent rect rather than handlers on the <svg>, so a
          pointer-down that lands on a node reaches the node instead of starting a drag.
        */}
        <rect
          x={0}
          y={0}
          width={viewport.width}
          height={viewport.height}
          fill="transparent"
          className="cursor-grab active:cursor-grabbing"
          data-testid="graph-pan-surface"
          onPointerDown={startPan}
          onPointerMove={movePan}
          onPointerUp={endPan}
          onPointerCancel={endPan}
        />

        <g transform={`translate(${pan.x} ${pan.y}) scale(${scale})`}>
          {/* Edges first, so nodes paint over their own connections. */}
          {edges.map((edge, index) => {
            const source = byId.get(edge.source);
            const target = byId.get(edge.target);
            if (!source || !target) return null;
            const timeAnchored = isTimeAnchored(edge);
            const isIncident = highlight?.incident.has(edge.id) ?? false;
            const dimmed = highlight !== null && !isIncident;
            // Staggered along the edge: every label at the midpoint collided on a real
            // 19-edge neighbourhood. See `edgeLabelPosition`.
            const label = edgeLabelPosition(source.x, source.y, target.x, target.y, index);
            return (
              /*
                Edges are `aria-hidden`: now that the subtree is exposed (see the
                `role="group"` note), their `<text>` labels would interleave with the node
                buttons as unattached fragments. The edge's semantics — direction, type
                and range — are what the list rendering carries in columns.
              */
              <g
                key={edge.id}
                data-testid={`graph-edge-${edge.id}`}
                data-dimmed={dimmed || undefined}
                aria-hidden="true"
                opacity={dimmed ? EDGE_RECEDED_OPACITY : 1}
              >
                <line
                  x1={source.x}
                  y1={source.y}
                  x2={target.x}
                  y2={target.y}
                  strokeWidth={isIncident ? EDGE_STROKE_HIGHLIGHTED : EDGE_STROKE}
                  // Dashed 4-3 = time-anchored. Both alphas are theme tokens, not raw
                  // rgba — SVG takes the `var()` directly, and `stroke-*` utilities are
                  // not generated for these.
                  stroke={timeAnchored ? 'var(--ev-graph-edge-anchored)' : 'var(--ev-graph-edge)'}
                  strokeDasharray={timeAnchored ? '4 3' : undefined}
                  data-time-anchored={timeAnchored}
                />
                {showAllEdgeLabels || isIncident ? (
                  <text
                    x={label.x}
                    y={label.y}
                    textAnchor="middle"
                    className="font-mono"
                    fontSize={META_SIZE}
                    fill="var(--ev-graph-edge-label)"
                  >
                    {edgeLabel(edge)}
                  </text>
                ) : null}
              </g>
            );
          })}

          {positioned.map((node) => {
            const paint = paintNode(node, node.isFocus);
            const title = node.title ?? labels.untitled;
            return (
              <g key={node.id}>
                {/*
                  A live node is a real button: keyboard reachable, Enter-activatable, and
                  announced. An SVG <g onClick> would be none of those.

                  A TOMBSTONE is none of them either — deliberately. The platform rule is
                  "retained and marked, never dropped, and never a link": a detail route
                  resolves the record and renders a not-found screen when it is gone, so a
                  pressable tombstone lands the reader on a 404. It keeps its dashed ring
                  (the marking) and loses only the affordance.
                */}
                <g
                  /*
                    A tombstone still needs a ROLE and a NAME, or it is the one node a
                    screen reader cannot tell is deleted: the dashed ring is a visual
                    marking only, and with no role its inner `<text>` would be read as a
                    plain live title.
                  */
                  role={node.tombstone ? 'img' : 'button'}
                  tabIndex={node.tombstone ? undefined : 0}
                  // The FULL title, never the clipped one — an ellipsis is a drawing
                  // constraint and must not reach the accessible name.
                  aria-label={node.tombstone ? `${title} ${labels.tombstone}` : title}
                  data-testid={`graph-node-${node.id}`}
                  data-focus-node={node.isFocus || undefined}
                  data-tombstone={node.tombstone || undefined}
                  className={
                    node.tombstone
                      ? 'opacity-70'
                      : 'cursor-pointer outline-none [&:focus-visible>circle]:brightness-150 [&:hover>circle]:brightness-150'
                  }
                  onPointerEnter={() => setHovered(node.id)}
                  onPointerLeave={() =>
                    setHovered((current) => (current === node.id ? null : current))
                  }
                  onFocus={() => setHovered(node.id)}
                  onBlur={() => setHovered((current) => (current === node.id ? null : current))}
                  onClick={node.tombstone ? undefined : () => onOpenNode(node)}
                  onKeyDown={
                    node.tombstone
                      ? undefined
                      : (event) => {
                          if (event.key === 'Enter' || event.key === ' ') {
                            event.preventDefault();
                            onOpenNode(node);
                          }
                        }
                  }
                >
                  <circle
                    cx={node.x}
                    cy={node.y}
                    r={paint.radius}
                    fill={paint.fill}
                    stroke={paint.stroke}
                    strokeWidth={paint.strokeWidth}
                    // A tombstone is retained and marked, never dropped.
                    strokeDasharray={node.tombstone ? '3 2' : undefined}
                  />
                  <text
                    x={node.x}
                    y={node.y + paint.radius + 12}
                    textAnchor="middle"
                    fontSize={NODE_TITLE_SIZE}
                    fontWeight={700}
                    fill="var(--ev-graph-node-label)"
                  >
                    {clip(title)}
                  </text>
                  <text
                    x={node.x}
                    y={node.y + paint.radius + 22}
                    textAnchor="middle"
                    className="font-mono"
                    fontSize={META_SIZE}
                    fill="var(--ev-graph-edge-label)"
                  >
                    {clip(nodeSublabel(node), 18)}
                  </text>
                </g>

                {node.chip !== null ? (
                  /*
                    COUNT-ONLY. Not a button, no cursor, no hover — see the module doc.
                  */
                  <g data-testid={`graph-truncation-${node.id}`} aria-hidden="true">
                    <line
                      x1={node.x}
                      y1={node.y}
                      x2={node.chip.x}
                      y2={node.chip.y}
                      stroke="var(--ev-graph-edge)"
                      strokeWidth={1}
                      opacity={CHIP_LEADER_OPACITY}
                    />
                    <circle
                      cx={node.chip.x}
                      cy={node.chip.y}
                      r={TRUNCATION_CHIP_RADIUS}
                      fill="var(--surface-raised-bg)"
                      stroke="var(--ev-graph-chip-border)"
                      strokeDasharray="3 2"
                      strokeWidth={1}
                    />
                    <text
                      x={node.chip.x}
                      y={node.chip.y + 3}
                      textAnchor="middle"
                      className="font-mono"
                      fontSize={META_SIZE}
                      fill="var(--ev-graph-edge-label)"
                    >
                      +{node.chip.count}
                    </text>
                  </g>
                ) : null}
              </g>
            );
          })}
        </g>
      </svg>
    </div>
  );
}
