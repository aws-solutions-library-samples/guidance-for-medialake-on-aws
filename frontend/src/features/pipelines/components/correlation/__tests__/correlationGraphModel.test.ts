/**
 * correlationGraphModel — layout and collapse rules.
 *
 * Only DRAWN edges place a node; an unresolved cause stays a root. Above the
 * threshold, same-pipeline runs in a column fold; singletons never do; edges into a
 * folded run re-target its group and deduplicate. Table rows are the same set.
 */

import { describe, expect, it } from 'vitest';
import type { CorrelationGraph, CorrelationNode } from '../../../api/correlations';
import {
  COLLAPSE_THRESHOLD,
  assignDepths,
  collapseGraph,
  describeExecution,
  layoutCollapsed,
  layoutNodes,
  runLabel,
  tableRows,
} from '../correlationGraphModel';

function node(id: string, over: Partial<CorrelationNode> = {}): CorrelationNode {
  return {
    executionId: id,
    pipelineId: `p-${id}`,
    pipelineName: `Pipeline ${id}`,
    pipelineVersion: 1,
    status: 'succeeded',
    statusCategory: 'terminal_success',
    startTime: 1000,
    endTime: 2000,
    durationSeconds: 1,
    errorType: null,
    triggerSource: 'event',
    triggerDetailType: null,
    correlationQuality: 'event',
    causeResolution: 'none',
    causeExecutionId: null,
    causeNodeRunId: null,
    triggerDepth: 0,
    rootExecutionId: id,
    parentExecutionId: null,
    environmentSlug: 'dev',
    isTest: false,
    ...over,
  };
}

function graph(
  nodes: CorrelationNode[],
  edges: Array<[string, string, 'cause' | 'spawn']> = []
): CorrelationGraph {
  return {
    correlationId: 'corr',
    snapshotRevision: 'r1',
    nodes,
    edges: edges.map(([from, to, kind]) => ({
      fromExecutionId: from,
      toExecutionId: to,
      kind,
      viaNodeRunId: null,
      triggerDetailType: null,
    })),
    roots: [],
    counts: {
      executions: nodes.length,
      edges: edges.length,
      terminal: 0,
      byStatus: {},
      byStatusCategory: {},
    },
    unresolvedEdges: 0,
    danglingCauses: [],
    truncated: false,
    graphComplete: true,
    final: true,
  };
}

describe('assignDepths', () => {
  it('places a node one past its deepest drawn predecessor', () => {
    const g = graph(
      [node('a'), node('b'), node('c'), node('d')],
      [
        ['a', 'b', 'cause'],
        ['b', 'c', 'cause'],
        ['a', 'c', 'cause'], // shorter path must not win
        ['c', 'd', 'spawn'],
      ]
    );
    const depths = assignDepths(g);
    expect(depths.get('a')).toBe(0);
    expect(depths.get('b')).toBe(1);
    expect(depths.get('c')).toBe(2);
    expect(depths.get('d')).toBe(3);
  });

  it('leaves an unresolved-cause run as a root rather than guessing a column', () => {
    const g = graph([node('producer'), node('consumer', { causeResolution: 'unresolved' })]);
    const depths = assignDepths(g);
    expect(depths.get('consumer')).toBe(0);
  });

  it('ignores an edge to a node not in the set', () => {
    const g = graph([node('a')], [['a', 'ghost', 'cause']]);
    expect(assignDepths(g).get('a')).toBe(0);
  });

  it('terminates on a malformed cycle', () => {
    const g = graph(
      [node('a'), node('b')],
      [
        ['a', 'b', 'cause'],
        ['b', 'a', 'cause'],
      ]
    );
    expect(() => assignDepths(g)).not.toThrow();
  });
});

describe('layoutNodes', () => {
  it('orders rows in a column by start time', () => {
    const g = graph(
      [node('root'), node('late', { startTime: 300 }), node('early', { startTime: 100 })],
      [
        ['root', 'late', 'cause'],
        ['root', 'early', 'cause'],
      ]
    );
    const layout = layoutNodes(g);
    const early = layout.find((l) => l.executionId === 'early')!;
    const late = layout.find((l) => l.executionId === 'late')!;
    expect(early.depth).toBe(1);
    expect(early.row).toBe(0);
    expect(late.row).toBe(1);
    expect(late.x).toBe(early.x);
    expect(late.y).toBeGreaterThan(early.y);
  });
});

describe('collapseGraph', () => {
  it('folds nothing at or below the threshold', () => {
    const nodes = Array.from({ length: COLLAPSE_THRESHOLD }, (_, i) =>
      node(`c${i}`, { pipelineId: 'consumer' })
    );
    const view = collapseGraph(graph(nodes));
    expect(view.collapsed).toBe(false);
    expect(view.groups).toEqual([]);
    expect(view.visible).toHaveLength(COLLAPSE_THRESHOLD);
  });

  function bigStory() {
    const producer = node('producer', { pipelineId: 'producer', startTime: 1 });
    const consumers = Array.from({ length: COLLAPSE_THRESHOLD + 5 }, (_, i) =>
      node(`c${i}`, { pipelineId: 'consumer', pipelineName: 'Consumer', startTime: 10 + i })
    );
    const loner = node('loner', { pipelineId: 'other', startTime: 5 });
    return graph(
      [producer, ...consumers, loner],
      [
        ...consumers.map((c): [string, string, 'cause'] => [
          producer.executionId,
          c.executionId,
          'cause',
        ]),
        ['producer', 'loner', 'cause'],
      ]
    );
  }

  it('folds same-pipeline runs in a column and never a singleton', () => {
    const view = collapseGraph(bigStory());
    expect(view.collapsed).toBe(true);
    expect(view.groups).toHaveLength(1);
    const group = view.groups[0];
    expect(group.groupId).toBe('group:1:consumer');
    expect(group.executionIds).toHaveLength(COLLAPSE_THRESHOLD + 5);
    expect(group.byStatus).toEqual({ succeeded: COLLAPSE_THRESHOLD + 5 });
    // producer (singleton at depth 0) and loner (singleton pipeline) stay visible.
    expect(view.visible.map((n) => n.executionId).sort()).toEqual(['loner', 'producer']);
  });

  it('re-targets and deduplicates edges into a folded group', () => {
    const view = collapseGraph(bigStory());
    const toGroup = view.edges.filter((e) => e.to === 'group:1:consumer');
    expect(toGroup).toHaveLength(1);
    expect(toGroup[0].from).toBe('producer');
    expect(view.edges.find((e) => e.to === 'loner')?.from).toBe('producer');
  });

  it('expands one group at a time', () => {
    const view = collapseGraph(bigStory(), new Set(['group:1:consumer']));
    expect(view.groups).toEqual([]);
    expect(view.collapsed).toBe(false);
    expect(view.visible).toHaveLength(COLLAPSE_THRESHOLD + 7);
  });

  it('positions a group in its column', () => {
    const g = bigStory();
    const view = collapseGraph(g);
    const positions = layoutCollapsed(g, view);
    expect(positions.get('producer')?.depth).toBe(0);
    expect(positions.get('group:1:consumer')?.depth).toBe(1);
    expect(positions.get('loner')?.depth).toBe(1);
    expect(positions.get('loner')?.x).toBe(positions.get('group:1:consumer')?.x);
  });
});

describe('tableRows', () => {
  it('yields every node with its drawn predecessor, ordered by depth then start', () => {
    const g = graph(
      [
        node('consumer', { startTime: 50 }),
        node('producer', { startTime: 10 }),
        node('orphan', { startTime: 5, causeResolution: 'unresolved' }),
      ],
      [['producer', 'consumer', 'cause']]
    );
    const rows = tableRows(g);
    expect(rows.map((r) => r.node.executionId)).toEqual(['orphan', 'producer', 'consumer']);
    expect(rows[2].from).toEqual({ executionId: 'producer', kind: 'cause' });
    expect(rows[2].fromNode?.pipelineName).toBe('Pipeline producer');
    expect(rows[0].from).toBeNull();
    expect(rows[0].fromNode).toBeNull();
    expect(rows[2].depth).toBe(1);
  });

  it('labels a run by pipeline name, then pipeline id, then execution id', () => {
    expect(runLabel(node('x'))).toBe('Pipeline x');
    expect(runLabel(node('x', { pipelineName: null, pipelineId: 'pipe-x' }))).toBe('pipe-x');
    expect(runLabel(node('x', { pipelineName: null, pipelineId: null }))).toBe('x');
  });

  it('prefers the cause edge over a spawn edge into the same node', () => {
    const g = graph(
      [node('a'), node('b'), node('c')],
      [
        ['a', 'c', 'spawn'],
        ['b', 'c', 'cause'],
      ]
    );
    expect(tableRows(g).find((r) => r.node.executionId === 'c')?.from).toEqual({
      executionId: 'b',
      kind: 'cause',
    });
  });
});

describe('describeExecution', () => {
  it('names the run by pipeline, status and start for a screen reader', () => {
    const t = (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key;
    const label = describeExecution(node('x', { status: 'failed' }), t);
    expect(label).toContain('PIPELINES.CORRELATIONS.NODE_LABEL');
    expect(label).toContain('"pipeline":"Pipeline x"');
    expect(label).toContain('PIPELINES.EXECUTIONS.STATUS.FAILED');
  });
});
