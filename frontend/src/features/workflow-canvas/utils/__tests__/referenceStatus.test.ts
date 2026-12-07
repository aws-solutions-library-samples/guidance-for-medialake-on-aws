/**
 * referenceStatus mirrors the server's `_reference_checks`: each case here is a case of
 * `backend/tests/pipelines/test_reference_validation.py`, in the same order.
 */

import { describe, expect, it } from 'vitest';
import {
  referenceFindings,
  singleReference,
  type ReferenceGraphEdge,
  type ReferenceGraphNode,
} from '../referenceStatus';

const node = (
  id: string,
  config: Record<string, unknown> = {},
  nodeType = 'test-node'
): ReferenceGraphNode => ({
  id,
  data: { label: `Step ${id}`, alias: id, nodeType, fieldValues: config },
});
const edge = (source: string, target: string): ReferenceGraphEdge => ({ source, target });
const trigger = node('t', {}, 'manual-trigger');
trigger.data.alias = 'trigger';

const findingsFor = (id: string, nodes: ReferenceGraphNode[], edges: ReferenceGraphEdge[]) => {
  const reader = nodes.find((n) => n.id === id)!;
  return referenceFindings(reader.data.fieldValues, id, nodes, edges);
};

describe('errors (PIPE_024)', () => {
  it('an upstream reference is valid', () => {
    const nodes = [trigger, node('a'), node('b', { x: '{{nodes.a.output.uri}}' })];
    expect(findingsFor('b', nodes, [edge('t', 'a'), edge('a', 'b')])).toEqual([]);
  });

  it('a trigger reference is valid', () => {
    const nodes = [trigger, node('a', { id: '{{nodes.trigger.output.assetId}}' })];
    expect(findingsFor('a', nodes, [edge('t', 'a')])).toEqual([]);
  });

  it('an unknown alias', () => {
    const nodes = [trigger, node('a', { x: '{{nodes.nope.output.uri}}' })];
    expect(findingsFor('a', nodes, [edge('t', 'a')])).toEqual([
      { match: '{{nodes.nope.', alias: 'nope', problem: 'not_found', severity: 'error' },
    ]);
  });

  it('prev is refused', () => {
    const nodes = [trigger, node('a', { x: '{{prev.output.uri}}' })];
    expect(findingsFor('a', nodes, [edge('t', 'a')])).toEqual([
      { match: '{{prev.output.uri}}', problem: 'prev', severity: 'error' },
    ]);
  });

  it('a self reference', () => {
    const nodes = [trigger, node('a', { x: '{{nodes.a.output.uri}}' })];
    expect(findingsFor('a', nodes, [edge('t', 'a')])[0]).toMatchObject({ problem: 'self' });
  });

  it('a downstream reference names the step', () => {
    const nodes = [trigger, node('a', { x: '{{nodes.b.output.uri}}' }), node('b')];
    expect(findingsFor('a', nodes, [edge('t', 'a'), edge('a', 'b')])).toEqual([
      { match: '{{nodes.b.', alias: 'b', problem: 'downstream', severity: 'error', step: 'Step b' },
    ]);
  });

  it('finds nested and embedded references', () => {
    const nodes = [trigger, node('a', { deep: [{ k: 'prefix-{{ nodes.zzz.output.p }}-suffix' }] })];
    expect(findingsFor('a', nodes, [edge('t', 'a')])).toHaveLength(1);
  });

  it('reports each bad alias once', () => {
    const nodes = [
      trigger,
      node('a', { x: '{{nodes.nope.output.a}}', y: '{{nodes.nope.output.b}}' }),
    ];
    expect(findingsFor('a', nodes, [edge('t', 'a')])).toHaveLength(1);
  });

  it('refuses a Map processor output, and a processor reads what its Map reads', () => {
    const nodes = [
      trigger,
      node('gen'),
      node('map', { processor: { node_instance_id: 'proc' } }, 'map-items'),
      node('proc', { items_from: '{{nodes.gen.output.items}}', own_map: '{{nodes.map.output.x}}' }),
      node('after', { x: '{{nodes.proc.output.uri}}', y: '{{nodes.map.output.uri}}' }),
    ];
    const edges = [edge('t', 'gen'), edge('gen', 'map'), edge('map', 'after')];
    expect(findingsFor('proc', nodes, edges)).toEqual([]);
    expect(findingsFor('after', nodes, edges)).toEqual([
      {
        match: '{{nodes.proc.',
        alias: 'proc',
        problem: 'map_processor',
        severity: 'error',
        step: 'Step map',
      },
    ]);
  });
});

describe('advice (PIPE_025)', () => {
  it('a sibling that is not upstream is a warning, not an error', () => {
    const nodes = [trigger, node('b'), node('c', { x: '{{nodes.b.output.uri}}' })];
    expect(findingsFor('c', nodes, [edge('t', 'b'), edge('t', 'c')])).toEqual([
      {
        match: '{{nodes.b.',
        alias: 'b',
        problem: 'not_upstream',
        severity: 'warning',
        step: 'Step b',
      },
    ]);
  });

  it('an upstream reference gets no advice', () => {
    const nodes = [trigger, node('a'), node('b', { x: '{{nodes.a.output.uri}}' })];
    expect(findingsFor('b', nodes, [edge('t', 'a'), edge('a', 'b')])).toEqual([]);
  });
});

describe('canvas details', () => {
  it('resolves a step with no authored alias by its label, as the serializer does', () => {
    const unaliased: ReferenceGraphNode = { id: 'p', data: { label: 'Proxy Finalize' } };
    const nodes = [trigger, unaliased, node('r', { x: '{{nodes.proxy_finalize.output.uri}}' })];
    expect(findingsFor('r', nodes, [edge('t', 'p'), edge('p', 'r')])).toEqual([]);
  });

  it('reads a Map processor from fieldValues or configuration, in either key style', () => {
    const map: ReferenceGraphNode = {
      id: 'map',
      data: {
        label: 'Map',
        alias: 'map',
        nodeType: 'map-items',
        configuration: { processor: { nodeInstanceId: 'proc' } },
      },
    };
    const nodes = [trigger, map, node('proc'), node('after', { x: '{{nodes.proc.output.uri}}' })];
    expect(findingsFor('after', nodes, [edge('t', 'map'), edge('map', 'after')])[0]).toMatchObject({
      problem: 'map_processor',
    });
  });
});

describe('singleReference', () => {
  it.each([
    ['{{nodes.on_proxy.output.asset_id}}', { alias: 'on_proxy', path: 'asset_id' }],
    ['  {{ nodes.on_proxy.output.a.b }}  ', { alias: 'on_proxy', path: 'a.b' }],
    ['s3://{{nodes.x.output.key}}', null],
    ['{{nodes.a.output.x}}{{nodes.b.output.y}}', null],
    ['{{prev.output.x}}', null],
    ['', null],
    [42, null],
  ])('%j → %j', (value, expected) => {
    expect(singleReference(value)).toEqual(expected);
  });
});
