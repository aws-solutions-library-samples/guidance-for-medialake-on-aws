/**
 * LineageExplorer
 *
 * Interactive derivation-tree view seeded on one representation, reached
 * from the asset-detail provenance line's "Explore lineage" action.
 *
 * - Renders representations, node runs, and pipeline runs as distinct
 *   vertex types via @xyflow/react (existing dependency — no new library).
 * - Upstream/downstream expansion is driven by the lineage traversal
 *   read: expand-on-demand (direction toggle + depth stepping), never
 *   fetch-the-world.
 * - Redacted stubs render as visibly locked placeholders — never dropped
 *   (cardinality honesty). SPAWNED edges are labeled.
 * - Honest truncation: `truncated: true` renders a "more exists — expand"
 *   marker.
 * - WCAG: a keyboard-navigable vertex list fallback accompanies the graph
 *   surface; selecting a vertex (graph click or list) opens its detail
 *   panel with links into the shipped UIs (asset detail, execution view).
 */

import { useCallback, useMemo, useState, type CSSProperties } from 'react';
import {
  ReactFlow,
  Background,
  Controls,
  Handle,
  Position,
  type Node,
  type Edge,
  type NodeProps,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
// Shared React Flow theming (--xy-* vars, edge/controls/minimap/selection
// overrides). Without this import the lineage flow only picked up themed
// chrome if a workflow-canvas route had already loaded the stylesheet —
// i.e. route-order-dependent theming.
import '@/features/workflow-canvas/styles/workflow-canvas.css';
import { clsx } from 'clsx';
import { GitBranch, Image as ImageIcon, Cog, Workflow, Lock } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Dialog, Button, Badge, Spinner } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useColorMode } from '@/stores/themeStore';
import { formatDateTime } from '../../utils/metadata-formatters';
import { InAppLink } from '@/shared/components/navigation';
import { useLineageTraversal } from '../../api/lineage';
import type { LineageDirection, LineageVertex, LineageTraversal } from '../../api/lineage';

// Layout — simple depth-layered positioning (upstream left, downstream right)

const COLUMN_WIDTH = 260;
const ROW_HEIGHT = 96;

/**
 * Edge anchor ids.
 *
 * React Flow resolves an edge's endpoints to `Handle` elements rendered
 * *inside* the node component. A custom node without them still draws fine —
 * but every edge touching it is dropped without a word (the
 * `.react-flow__edges` layer renders empty), which is exactly how this graph
 * came to show three vertices and no connections between them.
 *
 * Each card carries a source AND a target anchor on BOTH sides, because a
 * depth-layered lineage tree has edges crossing the columns in both
 * directions: `PRODUCED_BY` points from a representation back to the NodeRun
 * in the column to its LEFT, while `HAS_STEP` points from a PipelineRun
 * forward to its step. `layoutGraph` then picks the pair sitting on the two
 * cards' facing sides.
 */
const HANDLE = {
  targetLeft: 'in-left',
  targetRight: 'in-right',
  sourceLeft: 'out-left',
  sourceRight: 'out-right',
} as const;

/**
 * Anchors are geometry, not affordances — this graph is read-only
 * (`nodesConnectable={false}`), so they stay invisible and inert.
 *
 * Hidden via `opacity` specifically: React Flow measures handle bounds from
 * the live DOM box to place edge endpoints, and a `display: none` handle has
 * no box to measure.
 */
const EDGE_ANCHOR_STYLE: CSSProperties = { opacity: 0, pointerEvents: 'none' };

interface LineageNodeData {
  vertex: LineageVertex;
  selected: boolean;
  [key: string]: unknown;
}

function layoutGraph(data: LineageTraversal): { nodes: Node<LineageNodeData>[]; edges: Edge[] } {
  // Column index: upstream depths go left of the seed, downstream right.
  const columnOf = (v: LineageVertex): number =>
    v.depth === 0 ? 0 : v.direction === 'downstream' ? v.depth : -v.depth;

  const rowsPerColumn = new Map<number, number>();
  const columnByVertex = new Map<string, number>();
  const nodes: Node<LineageNodeData>[] = data.vertices.map((vertex) => {
    const column = columnOf(vertex);
    columnByVertex.set(vertex.vertexId, column);
    const row = rowsPerColumn.get(column) ?? 0;
    rowsPerColumn.set(column, row + 1);
    return {
      id: vertex.vertexId,
      type: 'lineageVertex',
      position: { x: column * COLUMN_WIDTH, y: row * ROW_HEIGHT },
      data: { vertex, selected: false },
      draggable: true,
    };
  });

  const nodeIds = new Set(nodes.map((n) => n.id));
  const edges: Edge[] = data.edges
    .filter((e) => nodeIds.has(e.from) && nodeIds.has(e.to))
    .map((e) => {
      // Anchor each line to the two cards' facing sides. Edge direction is
      // the graph's, not the layout's: an upstream `PRODUCED_BY` points from
      // a representation *back* to a lower column, so pinning every edge to
      // source-right/target-left would loop those the long way around both
      // cards. Columns are known here, so pick per edge instead.
      const pointsBackward = (columnByVertex.get(e.from) ?? 0) > (columnByVertex.get(e.to) ?? 0);
      return {
        id: `${e.from}->${e.to}:${e.label}`,
        source: e.from,
        target: e.to,
        sourceHandle: pointsBackward ? HANDLE.sourceLeft : HANDLE.sourceRight,
        targetHandle: pointsBackward ? HANDLE.targetRight : HANDLE.targetLeft,
        // SPAWNED composition edges carry an explicit label.
        label: e.label === 'SPAWNED' ? e.label : undefined,
        animated: e.label === 'SPAWNED',
        // Stroke and label colours come from the shared workflow-canvas
        // stylesheet imported above (--wf-edge-color / --xy-edge-label-*),
        // which is already themed for both colour modes. An inline override
        // here previously pinned the line to the much fainter --color-border
        // and bypassed that theming.
      };
    });

  return { nodes, edges };
}

// Vertex node renderer

function vertexTitle(
  vertex: LineageVertex,
  t: (key: string, opts?: Record<string, unknown>) => string
): string {
  if (vertex.redacted) return t('LINEAGE.REDACTED_VERTEX');
  const props = vertex.properties ?? {};
  switch (vertex.vertexType) {
    case 'representation':
      return props.representationId ?? vertex.vertexId;
    case 'node_run':
      return props.nodeId
        ? t('LINEAGE.NODE_RUN_TITLE', {
            nodeId: props.nodeId,
            nodeVersion: props.nodeVersion ?? '',
          })
        : (props.nodeRunId ?? vertex.vertexId);
    case 'pipeline_run':
      return props.pipelineId ?? props.pipelineRunId ?? vertex.vertexId;
    default:
      return vertex.vertexId;
  }
}

function VertexIcon({ vertex }: { vertex: LineageVertex }) {
  if (vertex.redacted) return <Lock aria-hidden className="h-4 w-4" />;
  if (vertex.vertexType === 'representation') return <ImageIcon aria-hidden className="h-4 w-4" />;
  if (vertex.vertexType === 'node_run') return <Cog aria-hidden className="h-4 w-4" />;
  return <Workflow aria-hidden className="h-4 w-4" />;
}

function LineageVertexNode({ data }: NodeProps<Node<LineageNodeData>>) {
  const { t } = useI18n(['assets']);
  const { vertex, selected } = data;

  return (
    <div
      className={clsx(
        // Raised (opaque Level-2) tier: these cards sit on a panel inside a
        // glass modal — a third translucent+blurred layer here stacked three
        // backdrop blurs. Depth now reads from elevation, not more glass.
        surfaceClasses('raised', { rounded: 'xl' }),
        'w-56 px-3 py-2 text-xs',
        vertex.redacted && 'border-dashed italic text-text-secondary',
        selected && 'ring-2 ring-primary'
      )}
      data-testid={vertex.redacted ? 'lineage-vertex-redacted' : 'lineage-vertex'}
    >
      {/* Edge anchors — see HANDLE. Without these React Flow has nowhere to
          terminate an edge on this node and drops it silently. */}
      <Handle
        type="target"
        id={HANDLE.targetLeft}
        position={Position.Left}
        isConnectable={false}
        style={EDGE_ANCHOR_STYLE}
      />
      <Handle
        type="source"
        id={HANDLE.sourceLeft}
        position={Position.Left}
        isConnectable={false}
        style={EDGE_ANCHOR_STYLE}
      />
      <Handle
        type="target"
        id={HANDLE.targetRight}
        position={Position.Right}
        isConnectable={false}
        style={EDGE_ANCHOR_STYLE}
      />
      <Handle
        type="source"
        id={HANDLE.sourceRight}
        position={Position.Right}
        isConnectable={false}
        style={EDGE_ANCHOR_STYLE}
      />
      <div className="flex items-center gap-1.5">
        <span className="text-text-secondary">
          <VertexIcon vertex={vertex} />
        </span>
        <span className="truncate font-medium text-text">{vertexTitle(vertex, t)}</span>
      </div>
      {!vertex.redacted && vertex.vertexType === 'node_run' && vertex.properties?.completedAt && (
        <p className="mt-1 truncate text-text-secondary">
          {formatDateTime(vertex.properties.completedAt)}
        </p>
      )}
      {vertex.redacted && <p className="mt-1 text-text-secondary">{t('LINEAGE.REDACTED_HINT')}</p>}
    </div>
  );
}

const nodeTypes = { lineageVertex: LineageVertexNode };

// Detail panel — navigates INTO the shipped UIs, not around them

function VertexDetailPanel({
  vertex,
  onOpenExecution,
  onClose,
}: {
  vertex: LineageVertex;
  onOpenExecution?: (executionId: string) => void;
  onClose: () => void;
}) {
  const { t } = useI18n(['assets', 'common']);
  const props = vertex.properties ?? {};

  return (
    <aside
      className={clsx(surfaceClasses('raised'), 'w-72 shrink-0 space-y-3 overflow-y-auto p-4')}
      aria-label={t('LINEAGE.DETAIL_PANEL_ARIA')}
    >
      <div className="flex items-center justify-between">
        <h4 className="text-sm font-medium text-text">
          {vertex.redacted
            ? t('LINEAGE.REDACTED_VERTEX')
            : t(`LINEAGE.TYPE_${vertex.vertexType.toUpperCase()}`)}
        </h4>
        <Button variant="ghost" size="sm" onPress={onClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
      </div>

      {vertex.redacted ? (
        <p className="text-sm text-text-secondary">{t('LINEAGE.REDACTED_HINT')}</p>
      ) : (
        <dl className="space-y-2 text-sm">
          {vertex.vertexType === 'representation' && (
            <>
              {props.representationId && (
                <DetailRow
                  label={t('LINEAGE.FIELD_REPRESENTATION')}
                  value={props.representationId}
                />
              )}
              {props.assetId && (
                <div>
                  <dt className="text-xs text-text-secondary">{t('LINEAGE.FIELD_ASSET')}</dt>
                  <dd>
                    <InAppLink
                      href={`/assets/${encodeURIComponent(props.assetId)}`}
                      className="text-primary underline-offset-2 hover:underline"
                    >
                      {props.assetId}
                    </InAppLink>
                  </dd>
                </div>
              )}
            </>
          )}
          {vertex.vertexType === 'node_run' && (
            <>
              {props.nodeId && (
                <DetailRow
                  label={t('LINEAGE.FIELD_NODE')}
                  value={`${props.nodeId}${props.nodeVersion ? ` v${props.nodeVersion}` : ''}`}
                />
              )}
              {props.status && <DetailRow label={t('LINEAGE.FIELD_STATUS')} value={props.status} />}
              {/* Fidelity note: timestamps are event-derived. */}
              {props.startedAt && (
                <DetailRow
                  label={t('LINEAGE.FIELD_STARTED')}
                  value={formatDateTime(props.startedAt)}
                />
              )}
              {props.completedAt && (
                <DetailRow
                  label={t('LINEAGE.FIELD_COMPLETED')}
                  value={formatDateTime(props.completedAt)}
                />
              )}
              <p className="text-xs italic text-text-secondary">{t('LINEAGE.FIDELITY_NOTE')}</p>
            </>
          )}
          {vertex.vertexType === 'pipeline_run' && (
            <>
              {props.pipelineId && (
                <DetailRow label={t('LINEAGE.FIELD_PIPELINE')} value={props.pipelineId} />
              )}
              {props.pipelineRunId && (
                <DetailRow label={t('LINEAGE.FIELD_RUN')} value={props.pipelineRunId} />
              )}
              {props.pipelineRunId && onOpenExecution && (
                <Button
                  variant="secondary"
                  size="sm"
                  onPress={() => onOpenExecution(String(props.pipelineRunId))}
                >
                  {t('PROVENANCE.VIEW_EXECUTION')}
                </Button>
              )}
            </>
          )}
        </dl>
      )}
    </aside>
  );
}

function DetailRow({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-text-secondary">{label}</dt>
      <dd className="break-all font-mono text-xs text-text">{value}</dd>
    </div>
  );
}

// Explorer

export interface LineageExplorerProps {
  isOpen: boolean;
  onClose: () => void;
  /** Owning asset id (query-key scope). */
  assetId: string;
  /** The seed representation. */
  representationId: string;
  /** Open an execution in the existing observability surface. */
  onOpenExecution?: (executionId: string) => void;
}

const MAX_DEPTH = 5;

export function LineageExplorer({
  isOpen,
  onClose,
  assetId,
  representationId,
  onOpenExecution,
}: LineageExplorerProps) {
  const { t } = useI18n(['assets', 'common']);
  const colorMode = useColorMode();
  const [direction, setDirection] = useState<LineageDirection>('both');
  const [depth, setDepth] = useState(3);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const { data, isPending, isError } = useLineageTraversal(
    assetId,
    { representationId, direction, depth },
    { enabled: isOpen }
  );

  const graph = useMemo(() => (data ? layoutGraph(data) : { nodes: [], edges: [] }), [data]);
  const nodes = useMemo(
    () =>
      graph.nodes.map((n) => ({
        ...n,
        data: { ...n.data, selected: n.id === selectedId },
      })),
    [graph.nodes, selectedId]
  );

  const selectedVertex = useMemo(
    () => data?.vertices.find((v) => v.vertexId === selectedId) ?? null,
    [data, selectedId]
  );

  const handleNodeClick = useCallback((_: unknown, node: Node) => {
    setSelectedId(node.id);
  }, []);

  const expandDepth = useCallback(() => {
    setDepth((d) => Math.min(d + 1, MAX_DEPTH));
  }, []);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="full" aria-label={t('LINEAGE.TITLE')}>
      <div className="flex h-full flex-col gap-3">
        {/* Header + controls */}
        <div className="flex flex-wrap items-center gap-3">
          <GitBranch aria-hidden className="h-5 w-5 text-text-secondary" />
          <h3 className="text-base font-medium text-text">{t('LINEAGE.TITLE')}</h3>
          <span className="font-mono text-xs text-text-secondary">{representationId}</span>

          <div className="ml-auto flex items-center gap-2">
            {(['upstream', 'both', 'downstream'] as const).map((d) => (
              <Button
                key={d}
                size="sm"
                variant={direction === d ? 'primary' : 'ghost'}
                onPress={() => setDirection(d)}
              >
                {t(`LINEAGE.DIRECTION_${d.toUpperCase()}`)}
              </Button>
            ))}
            <Button
              size="sm"
              variant="secondary"
              isDisabled={depth >= MAX_DEPTH}
              onPress={expandDepth}
            >
              {t('LINEAGE.EXPAND_DEPTH', { depth, max: MAX_DEPTH })}
            </Button>
            <Button size="sm" variant="ghost" onPress={onClose}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
          </div>
        </div>

        {/* Honest truncation marker. */}
        {data?.truncated && (
          <div role="status" className="flex items-center gap-2">
            <Badge variant="warning">{t('LINEAGE.TRUNCATED')}</Badge>
            <span className="text-xs text-text-secondary">{t('LINEAGE.TRUNCATED_HINT')}</span>
          </div>
        )}

        <div className="flex min-h-0 flex-1 gap-3">
          {/* Graph surface */}
          <div
            className={clsx(surfaceClasses('raised'), 'relative min-h-0 flex-1 overflow-hidden')}
            data-testid="lineage-graph"
          >
            {isPending && (
              <div className="flex h-full items-center justify-center">
                <Spinner label={t('LINEAGE.LOADING')} />
              </div>
            )}
            {isError && (
              <div className="flex h-full items-center justify-center">
                <p className="text-sm text-text-secondary">{t('LINEAGE.ERROR')}</p>
              </div>
            )}
            {!isPending && !isError && data && (
              <ReactFlow
                nodes={nodes}
                edges={graph.edges}
                nodeTypes={nodeTypes}
                onNodeClick={handleNodeClick}
                fitView
                minZoom={0.2}
                proOptions={{ hideAttribution: true }}
                nodesConnectable={false}
                edgesFocusable={false}
                // React Flow stamps this mode onto its own wrapper
                // (`<div class="react-flow light|dark">`) AND uses it to pick its
                // --xy-* defaults. It defaults to 'light', which both mismatched
                // the library's own chrome on dark themes and made the wrapper
                // match mode-scoped app rules. Drive it from the active theme.
                colorMode={colorMode}
              >
                <Background gap={16} size={1} color="var(--color-border)" />
                <Controls showInteractive={false} />
              </ReactFlow>
            )}
          </div>

          {/* Keyboard-navigable vertex list fallback (WCAG). */}
          <nav
            className={clsx(surfaceClasses('raised'), 'w-64 shrink-0 overflow-y-auto p-2')}
            aria-label={t('LINEAGE.VERTEX_LIST_ARIA')}
          >
            <h4 className="px-2 py-1 text-xs font-medium text-text-secondary">
              {t('LINEAGE.VERTEX_LIST', { count: data?.vertices.length ?? 0 })}
            </h4>
            <ul className="space-y-1">
              {(data?.vertices ?? []).map((vertex) => (
                <li key={vertex.vertexId}>
                  <button
                    type="button"
                    onClick={() => setSelectedId(vertex.vertexId)}
                    className={clsx(
                      'flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs',
                      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                      vertex.vertexId === selectedId
                        ? 'bg-primary/10 text-text'
                        : 'text-text-secondary hover:bg-surface'
                    )}
                  >
                    <span aria-hidden>
                      <VertexIcon vertex={vertex} />
                    </span>
                    <span className="min-w-0 flex-1 truncate">{vertexTitle(vertex, t)}</span>
                    <span className="shrink-0 font-mono">
                      {vertex.depth === 0
                        ? '·'
                        : `${vertex.direction === 'downstream' ? '+' : '−'}${vertex.depth}`}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </nav>

          {/* Detail panel for the selected vertex. */}
          {selectedVertex && (
            <VertexDetailPanel
              vertex={selectedVertex}
              onOpenExecution={onOpenExecution}
              onClose={() => setSelectedId(null)}
            />
          )}
        </div>
      </div>
    </Dialog>
  );
}
