/**
 * layoutOnOpen — the editor's open-time layout rule, against the SHIPPED templates.
 *
 * The bug this pins: a historical run drew a pipeline cleanly (the run view always
 * re-lays out), but opening the same pipeline in the editor showed its stored
 * template coordinates, which overlap for most shipped templates. These rows run the
 * real `body.json` of a template through the editor's own deserializer, so a template
 * edit or a layout regression fails here rather than on someone's screen.
 */

import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Edge, Node } from '@xyflow/react';

import { deserializePipeline } from '../../services/pipelineSerializer';
import { useWorkflowStore } from '../../store';
import { hasOverlappingNodes, layoutOnOpen, needsAutoLayout } from '../autoLayout';

const HERE = dirname(fileURLToPath(import.meta.url));
const TEMPLATES = resolve(HERE, '../../../../../../extensions/templates/resources/pipelines');

function template(name: string, version: string): { nodes: Node[]; edges: Edge[] } {
  const body = JSON.parse(readFileSync(resolve(TEMPLATES, name, version, 'body.json'), 'utf-8'));
  const { nodes, edges } = deserializePipeline(body);
  return { nodes: nodes as unknown as Node[], edges };
}

const positions = (nodes: Node[]) => nodes.map((n) => ({ id: n.id, ...n.position }));

describe('layoutOnOpen', () => {
  it('opens an overlapping shipped template auto-organized', () => {
    const { nodes, edges } = template('default-video-pipeline', '1.0.0');
    // Precondition: the stored coordinates really do overlap at render size.
    expect(hasOverlappingNodes(nodes)).toBe(true);

    const { nodes: laid, changed } = layoutOnOpen(nodes, edges);

    expect(changed).toBe(true);
    expect(hasOverlappingNodes(laid)).toBe(false);
    expect(needsAutoLayout(laid)).toBe(false);
    // Same nodes, same order — only positions move.
    expect(laid.map((n) => n.id)).toEqual(nodes.map((n) => n.id));
    expect(laid.map((n) => n.data)).toEqual(nodes.map((n) => n.data));
  });

  it('opens nodes stacked on the same spot auto-organized', () => {
    const { nodes, edges } = template('shot-detection-pipeline', '1.0.0');
    expect(needsAutoLayout(nodes)).toBe(true);

    const { nodes: laid, changed } = layoutOnOpen(nodes, edges);

    expect(changed).toBe(true);
    expect(needsAutoLayout(laid)).toBe(false);
    expect(hasOverlappingNodes(laid)).toBe(false);
  });

  it('opens a clean layout exactly as stored', () => {
    const { nodes, edges } = template('learn-first-pipeline', '1.0.0');
    expect(hasOverlappingNodes(nodes)).toBe(false);

    const { nodes: laid, changed } = layoutOnOpen(nodes, edges);

    expect(changed).toBe(false);
    expect(laid).toBe(nodes); // untouched, not merely equal
  });

  it('keeps a saved arrangement: what it laid out is left alone the next time', () => {
    // The round trip a user makes: open (tidied), save, open again.
    const { nodes, edges } = template('default-image-pipeline', '1.0.0');
    const first = layoutOnOpen(nodes, edges).nodes;
    // A person nudges one node somewhere clear and saves.
    const arranged = first.map((n, i) =>
      i === 0 ? { ...n, position: { x: n.position.x, y: n.position.y - 400 } } : n
    );
    expect(hasOverlappingNodes(arranged)).toBe(false);

    const reopened = layoutOnOpen(arranged, edges);

    expect(reopened.changed).toBe(false);
    expect(positions(reopened.nodes)).toEqual(positions(arranged));
  });

  it('is not an edit: the tidied graph loads clean, and only a real move is dirty', () => {
    // The sequence applyPipelineToCanvas runs: arrange, load, mark the baseline.
    const { nodes, edges } = template('default-video-pipeline', '1.0.0');
    const { nodes: laid } = layoutOnOpen(nodes, edges);
    const actions = useWorkflowStore.getState().actions;
    actions.setNodes(laid as never);
    actions.setEdges(edges);
    actions.markSaved();

    expect(useWorkflowStore.getState().isDirty).toBe(false);

    // A person moving a node is an edit, so Save persists the arrangement.
    const moved = useWorkflowStore
      .getState()
      .nodes.map((n, i) => (i === 0 ? { ...n, position: { x: n.position.x, y: -500 } } : n));
    actions.setNodes(moved);
    expect(useWorkflowStore.getState().isDirty).toBe(true);
  });
});
