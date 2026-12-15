/**
 * CorrelationGraphCanvas — one run chain's executions as a layered xyflow graph.
 *
 * Read-only: nodes are not draggable or connectable, so the canvas is a picture
 * of facts, not an editor. Every node is a real button (React Aria) with an
 * accessible name that says what it is — pipeline, status, when — so the graph is
 * walkable by keyboard and reads in a screen reader as a list of runs rather than
 * a cloud of unlabeled boxes. Edge animation follows the user's reduce-effects
 * preference. Above `COLLAPSE_THRESHOLD` nodes, same-pipeline executions in a
 * column fold into a group node that expands one group at a time.
 */

import { useMemo } from 'react';
import {
  Background,
  Handle,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Layers } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useReduceEffects } from '@/stores/themeStore';
import { formatRunTimestamp } from '../runStepModel';
import { Badge, Button, type BadgeVariant } from '@/shared/components/ui/primitives';
import type { CorrelationGraph, CorrelationNode } from '../../api/correlations';
import {
  NODE_HEIGHT,
  NODE_WIDTH,
  collapseGraph,
  describeExecution,
  layoutCollapsed,
  type CollapsedGroup,
} from './correlationGraphModel';

const STATUS_VARIANT: Record<string, BadgeVariant> = {
  running: 'primary',
  succeeded: 'success',
  failed: 'danger',
  timed_out: 'warning',
  aborted: 'default',
  cached: 'default',
};

export interface CorrelationGraphCanvasProps {
  graph: CorrelationGraph;
  /** The execution the drawer has open, highlighted on the canvas. */
  selectedExecutionId?: string | null;
  onSelectExecution: (executionId: string) => void;
  expandedGroups: ReadonlySet<string>;
  onExpandGroup: (groupId: string) => void;
}

interface ExecutionNodeData extends Record<string, unknown> {
  node: CorrelationNode;
  selected: boolean;
  onSelect: (executionId: string) => void;
}

interface GroupNodeData extends Record<string, unknown> {
  group: CollapsedGroup;
  onExpand: (groupId: string) => void;
}

function ExecutionFlowNode({ data }: NodeProps<Node<ExecutionNodeData>>) {
  const { t } = useI18n('workflows');
  const { node, selected, onSelect } = data;
  const variant = STATUS_VARIANT[node.status] ?? 'default';
  return (
    <>
      <Handle type="target" position={Position.Left} className="!opacity-0" />
      <Button
        variant="unstyled"
        onPress={() => onSelect(node.executionId)}
        aria-label={describeExecution(node, t)}
        aria-pressed={selected}
        data-testid={`correlation-node-${node.executionId}`}
        className={[
          'block rounded-lg border bg-surface-bg px-3 py-2 text-left shadow-sm outline-none transition-[box-shadow,border-color]',
          'focus-visible:ring-2 focus-visible:ring-primary',
          selected ? 'border-primary ring-1 ring-primary' : 'border-border hover:border-primary/60',
        ].join(' ')}
        style={{ width: NODE_WIDTH, minHeight: NODE_HEIGHT }}
      >
        <div className="flex items-start justify-between gap-2">
          <span
            className="min-w-0 truncate text-sm font-medium text-text"
            title={node.pipelineName ?? undefined}
          >
            {node.pipelineName ?? node.pipelineId ?? node.executionId}
          </span>
          <Badge variant={variant}>
            {t(`PIPELINES.EXECUTIONS.STATUS.${node.status.toUpperCase()}`)}
          </Badge>
        </div>
        {/* The file the run worked on when it recorded one; the run id otherwise. */}
        {node.subjectName ? (
          <div className="mt-1 truncate text-[11px] text-text" title={node.subjectName}>
            {node.subjectName}
          </div>
        ) : (
          <div className="mt-1 truncate font-mono text-[11px] text-text-secondary">
            {node.executionId}
          </div>
        )}
        <div className="mt-1 flex items-center justify-between text-[11px] text-text-secondary">
          <span>{node.startTime ? formatRunTimestamp(node.startTime) : '—'}</span>
          {node.causeResolution === 'unresolved' && (
            <span title={t('PIPELINES.CORRELATIONS.CAUSE_UNRESOLVED')}>
              {t('PIPELINES.CORRELATIONS.CAUSE_UNRESOLVED_SHORT')}
            </span>
          )}
        </div>
      </Button>
      <Handle type="source" position={Position.Right} className="!opacity-0" />
    </>
  );
}

function GroupFlowNode({ data }: NodeProps<Node<GroupNodeData>>) {
  const { t } = useI18n('workflows');
  const { group, onExpand } = data;
  const count = group.executionIds.length;
  return (
    <>
      <Handle type="target" position={Position.Left} className="!opacity-0" />
      <Button
        variant="unstyled"
        onPress={() => onExpand(group.groupId)}
        aria-label={t('PIPELINES.CORRELATIONS.GROUP_LABEL', {
          pipeline: group.pipelineName ?? group.pipelineId,
          count,
        })}
        aria-expanded={false}
        data-testid={`correlation-group-${group.groupId}`}
        className="block rounded-lg border border-dashed border-border bg-surface-bg px-3 py-2 text-left shadow-sm outline-none focus-visible:ring-2 focus-visible:ring-primary hover:border-primary/60"
        style={{ width: NODE_WIDTH, minHeight: NODE_HEIGHT }}
      >
        <div className="flex items-center gap-2">
          <Layers size={14} aria-hidden="true" className="text-text-secondary" />
          <span className="truncate text-sm font-medium text-text">
            {group.pipelineName ?? group.pipelineId}
          </span>
        </div>
        <div className="mt-1 text-[11px] text-text-secondary">
          {t('PIPELINES.CORRELATIONS.GROUP_COUNT', { count })}
        </div>
        <div className="mt-1 flex flex-wrap gap-1">
          {Object.entries(group.byStatus).map(([status, n]) => (
            <Badge key={status} variant={STATUS_VARIANT[status] ?? 'default'}>
              {n} {t(`PIPELINES.EXECUTIONS.STATUS.${status.toUpperCase()}`)}
            </Badge>
          ))}
        </div>
      </Button>
      <Handle type="source" position={Position.Right} className="!opacity-0" />
    </>
  );
}

const nodeTypes = { execution: ExecutionFlowNode, group: GroupFlowNode };

export function CorrelationGraphCanvas({
  graph,
  selectedExecutionId,
  onSelectExecution,
  expandedGroups,
  onExpandGroup,
}: CorrelationGraphCanvasProps) {
  const reduceEffects = useReduceEffects();

  const { nodes, edges } = useMemo(() => {
    const view = collapseGraph(graph, expandedGroups);
    const positions = layoutCollapsed(graph, view);
    const flowNodes: Node[] = [];
    for (const node of view.visible) {
      const pos = positions.get(node.executionId) ?? { x: 0, y: 0 };
      flowNodes.push({
        id: node.executionId,
        type: 'execution',
        position: { x: pos.x, y: pos.y },
        data: {
          node,
          selected: node.executionId === selectedExecutionId,
          onSelect: onSelectExecution,
        } satisfies ExecutionNodeData,
        draggable: false,
        connectable: false,
      });
    }
    for (const group of view.groups) {
      const pos = positions.get(group.groupId) ?? { x: 0, y: 0 };
      flowNodes.push({
        id: group.groupId,
        type: 'group',
        position: { x: pos.x, y: pos.y },
        data: { group, onExpand: onExpandGroup } satisfies GroupNodeData,
        draggable: false,
        connectable: false,
      });
    }
    const running = new Set(
      graph.nodes.filter((n) => n.status === 'running').map((n) => n.executionId)
    );
    const flowEdges: Edge[] = view.edges.map((edge) => ({
      id: edge.id,
      source: edge.from,
      target: edge.to,
      type: 'smoothstep',
      // A dashed line for a spawn (sub-pipeline) vs. solid for a cause edge — the
      // two kinds are different facts and must read differently.
      style: edge.kind === 'spawn' ? { strokeDasharray: '6 4' } : undefined,
      // Motion only where the target is still running, and never when the user
      // asked for reduced effects.
      animated: !reduceEffects && running.has(edge.to),
      focusable: false,
    }));
    return { nodes: flowNodes, edges: flowEdges };
  }, [graph, expandedGroups, selectedExecutionId, onSelectExecution, onExpandGroup, reduceEffects]);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable={false}
      edgesFocusable={false}
      deleteKeyCode={null}
      fitView
      fitViewOptions={{ padding: 0.2, maxZoom: 1 }}
      // The graph sits in the middle of a scrolling page. With the wheel bound to
      // zoom, a reader scrolling down to the cost panel had the page stop and the
      // graph shrink instead. The wheel now scrolls the page; Ctrl (or ⌘) + wheel
      // and a pinch still zoom, and drag still pans.
      zoomOnScroll={false}
      preventScrolling={false}
      proOptions={{ hideAttribution: true }}
      className="bg-wf-canvas-bg"
    >
      <Background gap={16} size={1} color="var(--color-border)" />
    </ReactFlow>
  );
}
