/**
 * What a freshly dropped block needs connected, and what on the canvas can feed it.
 *
 * A block's Needs are its members' inputs that nothing inside the block feeds
 * (`deriveProxyPorts`). A dropped block therefore arrives with those inputs
 * unconnected, and a save refuses it until they are. This lists them and, for
 * each, the outputs already on the canvas that could connect — by the same
 * compatibility rule a drag uses (`portsCompatible`), so the suggestion never
 * offers a connection the canvas would refuse.
 *
 * Ranked so the likely one is first:
 *   1. PRECEDENT — the source another copy of this block, already on the canvas,
 *      is fed from at the same input. The user wired it once; that is the best
 *      evidence there is. (Found live: without it, a second "Transcribe to
 *      metadata" was offered another block's internal output ahead of the
 *      trigger both existing copies read.)
 *   2. an output whose kinds match exactly, not merely through `any`;
 *   3. not an output another block uses INTERNALLY — that value belongs to that
 *      block's own chain, and reading it from outside is rarely what is meant;
 *   4. the node to the left of the drop (pipelines read left to right), nearest
 *      first.
 *
 * Pure: nodes in, plan out.
 */

import type { Edge } from '@xyflow/react';
import { portsCompatible, toPort, type PortDescriptor } from '../config/handleKinds';
import { deriveProxyPorts, type GroupableNode, type MemberHandle } from './blockGrouping';

export interface WiringCandidate {
  nodeId: string;
  nodeLabel: string;
  handle: string;
  handleLabel: string;
  /** True when the kinds match without `any` doing the work. */
  exact: boolean;
}

export interface BlockNeed {
  memberId: string;
  memberLabel: string;
  handle: string;
  handleLabel: string;
  candidates: WiringCandidate[];
}

interface CanvasNode extends GroupableNode {
  data: GroupableNode['data'] & { category?: string };
}

const port = (h: MemberHandle): PortDescriptor =>
  toPort({ name: h.id, kinds: h.kinds ?? h.dataTypes, label: h.label });

function exactMatch(source: PortDescriptor, target: PortDescriptor): boolean {
  return (
    !source.kinds.includes('any') &&
    !target.kinds.includes('any') &&
    source.kinds.some((k) => target.kinds.includes(k))
  );
}

export function planBlockWiring(
  blockInstanceId: string,
  nodes: readonly CanvasNode[],
  edges: readonly Edge[]
): BlockNeed[] {
  const members = nodes.filter((n) => n.data.blockInstanceId === blockInstanceId);
  if (members.length === 0) return [];
  const memberIds = new Set(members.map((m) => m.id));

  // Needs = inputs no member feeds, and that nothing else feeds yet either.
  const fedFromOutside = new Set(
    edges
      .filter((e) => memberIds.has(e.target))
      .map((e) => `${e.target}::${e.targetHandle ?? 'input'}`)
  );
  const { inputs } = deriveProxyPorts(members, edges);
  const open = inputs.filter((p) => !fedFromOutside.has(p.id));

  // Precedent: for each (member of this block type, input) already fed on the
  // canvas, which source feeds it. Member identity is `blockMemberId`, else the
  // node type — the same fallback block presets use.
  const d = (n: CanvasNode) => n.data as unknown as Record<string, unknown>;
  const sourceBlockId = d(members[0]).sourceBlockId as string | undefined;
  const memberKey = (n: CanvasNode) =>
    (d(n).blockMemberId as string | undefined) ??
    (d(n).nodeId as string | undefined) ??
    (d(n).type as string);
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const precedent = new Set<string>();
  if (sourceBlockId) {
    for (const e of edges) {
      const t = byId.get(e.target);
      if (!t || memberIds.has(t.id) || d(t).sourceBlockId !== sourceBlockId) continue;
      const src = byId.get(e.source);
      if (src && d(src).blockInstanceId === d(t).blockInstanceId) continue; // internal to that copy
      precedent.add(
        `${memberKey(t)}::${e.targetHandle ?? 'input'}::${e.source}::${e.sourceHandle ?? 'output'}`
      );
    }
  }
  // Outputs another block consumes inside itself.
  const internal = new Set<string>();
  for (const e of edges) {
    const a = byId.get(e.source);
    const b = byId.get(e.target);
    const inst = a && (d(a).blockInstanceId as string | undefined);
    if (inst && b && d(b).blockInstanceId === inst)
      internal.add(`${e.source}::${e.sourceHandle ?? 'output'}`);
  }

  const left = Math.min(...members.map((m) => m.position.x));
  const top = Math.min(...members.map((m) => m.position.y));
  const others = nodes.filter((n) => !memberIds.has(n.id));

  return open.map((need) => {
    const member = members.find((m) => m.id === need.memberId)!;
    const targetHandle = member.data.config?.inputs?.find((h) => h.id === need.handle);
    const target = port(targetHandle ?? { id: need.handle, kinds: need.kinds, label: need.label });

    const candidates: (WiringCandidate & { rank: number[] })[] = [];
    for (const n of others) {
      for (const h of n.data.config?.outputs ?? []) {
        const kinds = h.kinds ?? h.dataTypes ?? [];
        if (kinds.includes('error')) continue;
        const source = port(h);
        if (!portsCompatible(source, target)) continue;
        const exact = exactMatch(source, target);
        const precedented = precedent.has(`${memberKey(member)}::${need.handle}::${n.id}::${h.id}`);
        const isInternal = internal.has(`${n.id}::${h.id}`);
        const leftOf = n.position.x < left ? 0 : 1;
        const distance = Math.hypot(left - n.position.x, top - n.position.y);
        candidates.push({
          nodeId: n.id,
          nodeLabel: n.data.label,
          handle: h.id,
          handleLabel: h.label ?? h.id,
          exact,
          rank: [precedented ? 0 : 1, exact ? 0 : 1, isInternal ? 1 : 0, leftOf, distance],
        });
      }
    }
    candidates.sort((a, b) => {
      for (let i = 0; i < a.rank.length; i++)
        if (a.rank[i] !== b.rank[i]) return a.rank[i] - b.rank[i];
      return 0;
    });

    return {
      memberId: need.memberId,
      memberLabel: member.data.label,
      handle: need.handle,
      handleLabel: need.label,
      candidates: candidates.map((c) => ({
        nodeId: c.nodeId,
        nodeLabel: c.nodeLabel,
        handle: c.handle,
        handleLabel: c.handleLabel,
        exact: c.exact,
      })),
    };
  });
}
