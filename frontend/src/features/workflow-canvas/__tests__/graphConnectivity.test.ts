import { describe, expect, it } from 'vitest';
import {
  findDisconnectedNodes,
  mapProcessorEdges,
  mapProcessorInstanceIds,
  MAP_PROCESSOR_EDGE_PREFIX,
  type ConnectivityEdge,
  type ConnectivityNode,
} from '../utils/graphConnectivity';

const node = (id: string, nodeType = 'action', configuration?: Record<string, unknown>) =>
  ({ id, data: { nodeType, configuration } }) as ConnectivityNode;

const edge = (source: string, target: string): ConnectivityEdge => ({ source, target });

const mapNode = (id: string, processorId: string) =>
  node(id, 'map-items', { processor: { node_instance_id: processorId } });

describe('findDisconnectedNodes', () => {
  it('flags a node with no edges', () => {
    const nodes = [node('a'), node('b'), node('orphan')];
    const orphans = findDisconnectedNodes(nodes, [edge('a', 'b')]);
    expect(orphans.map((n) => n.id)).toEqual(['orphan']);
  });

  it('never flags a single-node graph', () => {
    expect(findDisconnectedNodes([node('only')], [])).toEqual([]);
  });

  it('exempts a map-items processor, which has no edge BY DESIGN', () => {
    // Regression: Save rejected every map pipeline as having a disconnected
    // node, so the toast fired and nothing was ever persisted. The compiled
    // Map chain feeds the processor one chunk per iteration.
    const nodes = [node('trigger'), node('producer'), mapNode('map', 'proc'), node('proc')];
    const edges = [edge('trigger', 'producer'), edge('producer', 'map')];

    expect(findDisconnectedNodes(nodes, edges)).toEqual([]);
  });

  it('still flags a genuine orphan alongside an exempt processor', () => {
    const nodes = [node('trigger'), mapNode('map', 'proc'), node('proc'), node('forgotten')];
    const orphans = findDisconnectedNodes(nodes, [edge('trigger', 'map')]);
    expect(orphans.map((n) => n.id)).toEqual(['forgotten']);
  });

  it('does not exempt an unrelated node just because a map node exists', () => {
    const nodes = [node('trigger'), mapNode('map', 'proc'), node('proc'), node('other')];
    const orphans = findDisconnectedNodes(nodes, [edge('trigger', 'map')]);
    expect(orphans.map((n) => n.id)).toContain('other');
    expect(orphans.map((n) => n.id)).not.toContain('proc');
  });
});

describe('mapProcessorInstanceIds', () => {
  it('collects every referenced processor', () => {
    const nodes = [mapNode('m1', 'p1'), mapNode('m2', 'p2'), node('x')];
    expect([...mapProcessorInstanceIds(nodes)].sort()).toEqual(['p1', 'p2']);
  });

  it('ignores a map node with no processor configured yet', () => {
    expect(mapProcessorInstanceIds([node('m', 'map-items', {})]).size).toBe(0);
  });
});

describe('mapProcessorEdges', () => {
  it('links a map node to the node it runs per chunk', () => {
    const nodes = [node('producer'), mapNode('map', 'proc'), node('proc')];
    const edges = mapProcessorEdges(nodes, 'Runs per chunk');

    expect(edges).toHaveLength(1);
    expect(edges[0]).toMatchObject({
      source: 'map',
      target: 'proc',
      label: 'Runs per chunk',
      // A built-in edge type: the canvas' custom default edge renders a delete
      // affordance and ignores `label`.
      type: 'smoothstep',
      // Derived: the user must not be able to select or delete it, and it must
      // be visually distinct from a real data edge.
      deletable: false,
      selectable: false,
      data: { derived: true },
    });
    expect(edges[0]!.style.strokeDasharray).toBeTruthy();
    expect(edges[0]!.id.startsWith(MAP_PROCESSOR_EDGE_PREFIX)).toBe(true);
  });

  it('draws nothing for a dangling processor reference', () => {
    // The form and the deploy report this; the canvas must not draw an edge to
    // a node that is not there.
    const nodes = [mapNode('map', 'deleted-node')];
    expect(mapProcessorEdges(nodes, 'Runs per chunk')).toEqual([]);
  });

  it('draws nothing when no processor is configured yet', () => {
    expect(mapProcessorEdges([node('m', 'map-items', {})], 'Runs per chunk')).toEqual([]);
  });

  it('handles several map nodes independently', () => {
    const nodes = [mapNode('m1', 'p1'), node('p1'), mapNode('m2', 'p2'), node('p2')];
    const edges = mapProcessorEdges(nodes, 'Runs per chunk');
    expect(edges.map((e) => `${e.source}->${e.target}`)).toEqual(['m1->p1', 'm2->p2']);
  });

  it('produces ids that cannot collide with stored edge ids', () => {
    const edges = mapProcessorEdges([mapNode('m', 'p'), node('p')], 'Runs per chunk');
    // Serialization filters on this prefix, so it must be present and stable.
    expect(edges[0]!.id).toBe(`${MAP_PROCESSOR_EDGE_PREFIX}m->p`);
  });
});

/**
 * The stored pipeline reads back snake_case, but the as-ran execution snapshot
 * comes through the camelCase API envelope. Reading only one spelling is why
 * the derived link rendered in the editor and silently vanished in Replay.
 */
describe('map processor config key styles', () => {
  const camelMapNode = (id: string, processorId: string) =>
    node(id, 'map-items', { processor: { nodeInstanceId: processorId } });

  it('draws the derived edge from a camelCase snapshot config', () => {
    const edges = mapProcessorEdges([camelMapNode('m', 'p'), node('p')], 'Runs per chunk');
    expect(edges).toHaveLength(1);
    expect(edges[0]).toMatchObject({
      id: `${MAP_PROCESSOR_EDGE_PREFIX}m->p`,
      source: 'm',
      target: 'p',
    });
  });

  it('exempts a camelCase-referenced processor from the disconnected check', () => {
    expect(mapProcessorInstanceIds([camelMapNode('m', 'p')])).toEqual(new Set(['p']));
    expect(
      findDisconnectedNodes([camelMapNode('m', 'p'), node('p'), node('a')], [edge('a', 'm')])
    ).toEqual([]);
  });

  it('prefers the snake_case key when a config carries both', () => {
    const both = node('m', 'map-items', {
      processor: { node_instance_id: 'p', nodeInstanceId: 'other' },
    });
    const edges = mapProcessorEdges([both, node('p'), node('other')], 'Runs per chunk');
    expect(edges.map((e) => e.target)).toEqual(['p']);
  });
});

describe('mapProcessorEdges label override', () => {
  it('uses the per-map label when the caller supplies one', () => {
    const edges = mapProcessorEdges([mapNode('m', 'p'), node('p')], 'Runs per chunk', (id) =>
      id === 'm' ? 'Runs per chunk · ×5' : undefined
    );
    expect(edges[0].label).toBe('Runs per chunk · ×5');
  });

  it('falls back to the static label when the override returns nothing', () => {
    const edges = mapProcessorEdges(
      [mapNode('m', 'p'), node('p')],
      'Runs per chunk',
      () => undefined
    );
    expect(edges[0].label).toBe('Runs per chunk');
  });
});
