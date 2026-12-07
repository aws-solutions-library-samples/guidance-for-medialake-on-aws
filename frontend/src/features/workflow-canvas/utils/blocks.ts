/**
 * Blocks on the canvas — the two directions.
 *
 *   extractBlock   selection on a canvas   →  SaveBlockRequest (what the API stores)
 *   placeBlock     Block from the API      →  nodes + edges to add, re-aliased
 *
 * Placement is the paste path with a different source: the same `reAlias` that
 * keeps a pasted trio reading from itself keeps a dropped block reading from
 * itself. Each placed member records `sourceBlockId`/`sourceBlockVersion` so the
 * canvas can later group them, and so provenance can say which block a node
 * came from — the same role `sourcePresetId` plays for a preset-applied node.
 *
 * Pure: no store, no React. The caller supplies the catalog it already has.
 */

import type { Edge } from '@xyflow/react';
import { buildNodeConfig, computeUniqueNodeLabel } from '../store/workflowStore';
import type { WorkflowNode } from './connectionValidator';
import { carryHandles } from './nodeSpec';
import { effectiveAlias, reAlias } from './reAlias';
import type { Block, BlockEdge, BlockMember, SaveBlockRequest } from '../api/blockHooks';
import type { NodeSummary } from '../api/nodeTypes';

// ---------------------------------------------------------------------------
// Canvas → block
// ---------------------------------------------------------------------------

/**
 * The selection as a block body. Only edges BETWEEN selected nodes are kept;
 * an edge to something outside the selection is what the user reconnects after
 * dropping, not part of the block.
 *
 * Positions are sent as they are on the canvas; the API re-bases them.
 */
export function extractBlock(
  nodes: readonly WorkflowNode[],
  edges: readonly Edge[],
  selectedIds: readonly string[],
  meta: { name: string; description?: string; tags?: string[]; category?: string }
): SaveBlockRequest {
  const ids = new Set(selectedIds);
  const picked = nodes.filter((n) => ids.has(n.id));

  const members: BlockMember[] = picked.map((n) => ({
    memberId: n.id,
    nodeType: (n.data.nodeId as string) ?? (n.data.type as string),
    version: n.data.version as string,
    alias: effectiveAlias(n.data as { label: string; alias?: string }),
    label: n.data.label as string,
    position: { x: n.position.x, y: n.position.y },
    configuration: {
      ...((n.data.configuration as Record<string, unknown> | undefined) ?? {}),
      ...((n.data.fieldValues as Record<string, unknown> | undefined) ?? {}),
    },
    faceOverrides: (n.data.faceOverrides as Record<string, unknown> | undefined) ?? null,
  }));

  const inner: BlockEdge[] = edges
    .filter((e) => ids.has(e.source) && ids.has(e.target))
    .map((e) => ({
      source: e.source,
      sourceHandle: e.sourceHandle ?? 'output',
      target: e.target,
      targetHandle: e.targetHandle ?? 'input',
    }));

  return {
    name: meta.name,
    description: meta.description ?? '',
    tags: meta.tags ?? [],
    category: meta.category ?? dominantCategory(picked),
    members,
    edges: inner,
  };
}

/** The category most of the selection belongs to — a sensible default for the block. */
function dominantCategory(nodes: readonly WorkflowNode[]): string {
  const counts = new Map<string, number>();
  for (const n of nodes) {
    const c = (n.data.category as string | undefined) ?? 'flow';
    counts.set(c, (counts.get(c) ?? 0) + 1);
  }
  let best = 'flow';
  let bestCount = -1;
  for (const [c, count] of counts) {
    if (count > bestCount) {
      best = c;
      bestCount = count;
    }
  }
  return best;
}

// ---------------------------------------------------------------------------
// Block → canvas
// ---------------------------------------------------------------------------

export interface PlaceBlockOptions {
  /** Where the block's top-left lands, in flow coordinates. */
  at: { x: number; y: number };
  /** The palette catalog, for handle definitions. */
  catalog: readonly NodeSummary[];
  /** The target canvas's nodes — for label and alias uniqueness. */
  existing: readonly WorkflowNode[];
  /** Id factory — injectable for deterministic tests. */
  newId?: () => string;
}

/**
 * Turn a block into nodes and edges ready for `addSubgraph`.
 *
 * Members are built exactly the way a palette drop or a pipeline load builds a
 * node (`buildNodeConfig` + `carryHandles`), so a placed member has the same
 * hover cards, glyphs and reference picker as any other node.
 */
export function placeBlock(
  block: Block,
  opts: PlaceBlockOptions
): { nodes: WorkflowNode[]; edges: Edge[]; blockInstanceId: string } {
  const newId = opts.newId ?? (() => crypto.randomUUID());
  const blockInstanceId = newId();
  const summaryByNodeId = new Map(opts.catalog.map((s) => [s.nodeId, s]));
  const labels = opts.existing.map((n) => n.data.label as string);
  const idMap = new Map<string, string>();

  const placed = block.members.map((m) => {
    const id = newId();
    idMap.set(m.memberId, id);
    const summary = summaryByNodeId.get(m.nodeType);
    const conns = summary?.connections;
    const config = buildNodeConfig({
      nodeId: m.nodeType,
      version: m.version,
      title: m.label || summary?.title || m.nodeType,
      category: block.category || summary?.category || 'flow',
      inputs: carryHandles(conns?.inputs as never, false),
      outputs: carryHandles(conns?.outputs as never, true),
      dynamicOutputs: conns?.dynamic_outputs ?? conns?.dynamicOutputs,
    });
    const label = computeUniqueNodeLabel(m.label || config.label, labels);
    labels.push(label);
    return {
      id,
      type: 'aiNode',
      position: { x: opts.at.x + m.position.x, y: opts.at.y + m.position.y },
      data: {
        nodeId: m.nodeType,
        nodeType: m.nodeType,
        version: m.version,
        type: m.nodeType,
        label,
        alias: m.alias,
        category: config.category,
        config,
        fieldValues: { ...m.configuration },
        faceOverrides: m.faceOverrides ?? m.face_overrides ?? undefined,
        status: 'idle',
        // Provenance — which block placed this node, and which placement.
        sourceBlockId: block.blockId,
        sourceBlockVersion: block.version,
        blockInstanceId,
        // Which member this is, so a block preset can find its entry.
        blockMemberId: m.memberId,
      },
    } as unknown as WorkflowNode;
  });

  const { nodes } = reAlias(
    placed as never,
    opts.existing.map((n) => effectiveAlias(n.data as { label: string; alias?: string }))
  );

  const edges: Edge[] = block.edges.flatMap((e) => {
    const source = idMap.get(e.source);
    const target = idMap.get(e.target);
    if (!source || !target) return [];
    return [
      {
        id: `${source}-${e.sourceHandle}-${target}-${e.targetHandle}`,
        source,
        sourceHandle: e.sourceHandle,
        target,
        targetHandle: e.targetHandle,
        type: 'default',
      },
    ];
  });

  return { nodes: nodes as unknown as WorkflowNode[], edges, blockInstanceId };
}
