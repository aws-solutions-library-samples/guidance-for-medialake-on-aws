/**
 * Canvas clipboard — copy, paste and duplicate a selection of nodes.
 *
 * The clipboard is a serialised subgraph: the selected nodes and the edges
 * whose BOTH ends are selected. It lives in localStorage rather than the
 * system clipboard so paste works across pipelines and tabs without a
 * permissions prompt, and so a paste never has to parse arbitrary text that
 * happens to be on the OS clipboard.
 *
 * Paste and duplicate mint new instance ids (a React Flow node id is the
 * instance identity; two nodes may not share one), remap the edges onto the
 * new ids, re-derive unique display labels against the target canvas, and
 * offset the positions so the copy is visibly a copy rather than a stack.
 */

import type { Edge } from '@xyflow/react';
import { computeUniqueNodeLabel } from '../store/workflowStore';
import { effectiveAlias, reAlias } from './reAlias';
import type { WorkflowNode } from './connectionValidator';

export const CLIPBOARD_KEY = 'mlake-canvas-clipboard';
export const CLIPBOARD_VERSION = 1;

/** Offset applied to a duplicate / same-canvas paste, in canvas pixels. */
export const PASTE_OFFSET = 32;

export interface CanvasClipboard {
  version: typeof CLIPBOARD_VERSION;
  nodes: WorkflowNode[];
  edges: Edge[];
}

/** The subgraph induced by `nodeIds`: those nodes plus the edges inside them. */
export function extractSubgraph(
  nodes: WorkflowNode[],
  edges: Edge[],
  nodeIds: readonly string[]
): CanvasClipboard {
  const ids = new Set(nodeIds);
  const picked = nodes
    .filter((n) => ids.has(n.id))
    .map((n) => {
      // Selection/drag flags are React Flow's, not the node's.
      const copy = { ...n } as WorkflowNode & { selected?: boolean; dragging?: boolean };
      delete copy.selected;
      delete copy.dragging;
      return copy as WorkflowNode;
    });
  const inner = edges
    .filter((e) => ids.has(e.source) && ids.has(e.target))
    .map((e) => {
      const copy = { ...e };
      delete copy.selected;
      return copy;
    });
  return { version: CLIPBOARD_VERSION, nodes: picked, edges: inner };
}

export function writeClipboard(clip: CanvasClipboard): void {
  try {
    localStorage.setItem(CLIPBOARD_KEY, JSON.stringify(clip));
  } catch {
    // Storage full or unavailable: the copy simply does not persist.
  }
}

export function readClipboard(): CanvasClipboard | null {
  try {
    const raw = localStorage.getItem(CLIPBOARD_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CanvasClipboard>;
    if (parsed.version !== CLIPBOARD_VERSION || !Array.isArray(parsed.nodes)) return null;
    return { version: CLIPBOARD_VERSION, nodes: parsed.nodes, edges: parsed.edges ?? [] };
  } catch {
    return null;
  }
}

export interface MaterialiseOptions {
  /** Labels already on the target canvas, so copies get "(2)", "(3)", … */
  existingLabels: readonly string[];
  /**
   * Aliases already on the target canvas. Pasted nodes whose alias collides are
   * renamed, and the references between them follow — see `reAlias`. Omitting
   * this reproduces the old behaviour, where a same-canvas paste read from the
   * ORIGINAL nodes; every caller should pass it.
   */
  existingAliases?: readonly string[];
  /** Translation applied to every pasted position. */
  offset?: { x: number; y: number };
  /** Id factory — injectable for deterministic tests. */
  newId?: () => string;
}

/**
 * Turn a clipboard into nodes and edges that can be added to a canvas: new
 * ids, remapped edges, unique labels AND aliases, internal references rewritten
 * to the new aliases, offset positions, idle status.
 */
export function materialise(
  clip: CanvasClipboard,
  opts: MaterialiseOptions
): { nodes: WorkflowNode[]; edges: Edge[] } {
  const newId = opts.newId ?? (() => crypto.randomUUID());
  const offset = opts.offset ?? { x: PASTE_OFFSET, y: PASTE_OFFSET };
  const idMap = new Map<string, string>();
  const labels = [...opts.existingLabels];

  // A copied block must become a NEW block, not more members of the original:
  // the canvas groups by `blockInstanceId`, so a duplicate that kept it would
  // merge into its source as one six-node group. One fresh id per source
  // instance, so copying two blocks at once still yields two blocks.
  const instanceMap = new Map<string, string>();
  const placed = clip.nodes.map((n) => {
    const id = newId();
    idMap.set(n.id, id);
    const srcInstance = n.data.blockInstanceId as string | undefined;
    if (srcInstance && !instanceMap.has(srcInstance)) instanceMap.set(srcInstance, newId());
    const label = computeUniqueNodeLabel(n.data.label, labels);
    labels.push(label);
    return {
      ...n,
      id,
      position: { x: n.position.x + offset.x, y: n.position.y + offset.y },
      // Pin the alias BEFORE the label changes hands: an unpinned alias derives
      // from the label, and "Audio Proxy (2)" would otherwise silently become a
      // different alias from the one the copied references name.
      data: {
        ...n.data,
        alias: effectiveAlias(n.data),
        label,
        status: 'idle' as const,
        ...(srcInstance ? { blockInstanceId: instanceMap.get(srcInstance) } : {}),
      },
    } as WorkflowNode;
  });

  const { nodes } = reAlias(placed, opts.existingAliases ?? []);

  const edges = clip.edges.flatMap((e) => {
    const source = idMap.get(e.source);
    const target = idMap.get(e.target);
    if (!source || !target) return [];
    return [
      {
        ...e,
        id: `${source}-${e.sourceHandle}-${target}-${e.targetHandle}`,
        source,
        target,
      },
    ];
  });

  return { nodes, edges };
}
