/**
 * referenceStatus — classify each `{{nodes.<alias>.*}}` and `{{prev.*}}` reference in a
 * step's text against the canvas graph, as the pipelines service does on save.
 *
 * A port of `_reference_checks` (`backend/src/pipelines/domain/validation.py`), with the
 * same two classes:
 *
 * - **error** (PIPE_024, blocks Save): a retired `{{prev.*}}` reference; an alias no step
 *   has; the step's own alias; a step downstream of the reader; a Map processor, which
 *   writes per chunk under its Map and never a node output.
 * - **warning** (PIPE_025, advisory): an existing step that is not upstream, which
 *   resolves only if it has finished first. Shipped templates rely on this.
 *
 * A Map processor reads with its Map's position in the graph, so a processor referencing
 * what its Map can read is fine, and a processor referencing its own Map is fine too.
 *
 * Pure: no store, no React.
 */

import { effectiveAlias, type AliasedNodeData } from './reAlias';

// The server's patterns, verbatim (validation.py `_NODES_REFERENCE`, `_PREV_REFERENCE`).
const NODES_REFERENCE = /\{\{\s*nodes\.([A-Za-z0-9_-]+)\./g;
const PREV_REFERENCE = /\{\{\s*prev\.[^}]*\}\}/g;
/** Exactly one reference and nothing else: what the reference chip shows. */
const SINGLE_REFERENCE = /^\{\{\s*nodes\.([A-Za-z0-9_-]+)\.output\.([A-Za-z0-9_.]+?)\s*\}\}$/;
const MAP_NODE_TYPE = 'map-items';

export interface ReferenceGraphNode {
  id: string;
  data: AliasedNodeData & { nodeType?: string };
}

export interface ReferenceGraphEdge {
  source: string;
  target: string;
}

export type ReferenceProblem =
  'prev' | 'not_found' | 'self' | 'map_processor' | 'downstream' | 'not_upstream';

export interface ReferenceFinding {
  /** The matched text: the whole `{{prev.*}}` reference, or `{{nodes.<alias>.` for a node. */
  match: string;
  /** The alias a `nodes` reference names; absent for `prev`. */
  alias?: string;
  problem: ReferenceProblem;
  severity: 'error' | 'warning';
  /**
   * The step the message names: the referenced step's label (downstream, not upstream), or
   * the Map step's label to reference instead (map_processor).
   */
  step?: string;
}

/** A parsed single reference: the step it reads and the output path. */
export interface SingleReference {
  alias: string;
  path: string;
}

/** The reference a value is, when its trimmed text is exactly one node reference. */
export function singleReference(value: unknown): SingleReference | null {
  if (typeof value !== 'string') return null;
  const match = SINGLE_REFERENCE.exec(value.trim());
  return match ? { alias: match[1]!, path: match[2]! } : null;
}

function strings(value: unknown, out: string[] = []): string[] {
  if (typeof value === 'string') out.push(value);
  else if (Array.isArray(value)) value.forEach((item) => strings(item, out));
  else if (value && typeof value === 'object')
    Object.values(value).forEach((item) => strings(item, out));
  return out;
}

function values(node: ReferenceGraphNode): Record<string, unknown> {
  return { ...(node.data.configuration ?? {}), ...(node.data.fieldValues ?? {}) };
}

function closure(start: string, graph: Map<string, Set<string>>): Set<string> {
  const seen = new Set<string>();
  const stack = [...(graph.get(start) ?? [])];
  while (stack.length) {
    const current = stack.pop()!;
    if (!seen.has(current)) {
      seen.add(current);
      stack.push(...(graph.get(current) ?? []));
    }
  }
  return seen;
}

/**
 * Classify every reference in `value` (any string, array or object of them), read by the
 * step `readerId`. A clean reference yields no finding. Each alias is reported once.
 */
export function referenceFindings(
  value: unknown,
  readerId: string,
  nodes: readonly ReferenceGraphNode[],
  edges: readonly ReferenceGraphEdge[]
): ReferenceFinding[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const byAlias = new Map<string, string>();
  for (const node of nodes) byAlias.set(effectiveAlias(node.data), node.id);
  const succ = new Map<string, Set<string>>(nodes.map((n) => [n.id, new Set<string>()]));
  const pred = new Map<string, Set<string>>(nodes.map((n) => [n.id, new Set<string>()]));
  for (const edge of edges) {
    if (succ.has(edge.source) && pred.has(edge.target)) {
      succ.get(edge.source)!.add(edge.target);
      pred.get(edge.target)!.add(edge.source);
    }
  }
  const processorOf = new Map<string, string>();
  for (const node of nodes) {
    if (node.data.nodeType !== MAP_NODE_TYPE) continue;
    const processor = values(node).processor as
      { node_instance_id?: unknown; nodeInstanceId?: unknown } | undefined;
    const target = processor?.node_instance_id ?? processor?.nodeInstanceId;
    if (typeof target === 'string' && byId.has(target)) processorOf.set(target, node.id);
  }

  const reader = processorOf.get(readerId) ?? readerId;
  const ancestors = closure(reader, pred);
  const descendants = closure(reader, succ);
  const label = (id: string) => byId.get(id)?.data.label ?? id;

  const findings: ReferenceFinding[] = [];
  const seen = new Set<string>();
  for (const text of strings(value)) {
    for (const match of text.matchAll(PREV_REFERENCE)) {
      if (seen.has(`prev:${match[0]}`)) continue;
      seen.add(`prev:${match[0]}`);
      findings.push({ match: match[0], problem: 'prev', severity: 'error' });
    }
    for (const match of text.matchAll(NODES_REFERENCE)) {
      const alias = match[1]!;
      if (seen.has(`nodes:${alias}`)) continue;
      seen.add(`nodes:${alias}`);
      const target = byAlias.get(alias);
      const base = { match: match[0], alias };
      if (target === undefined) {
        findings.push({ ...base, problem: 'not_found', severity: 'error' });
      } else if (target === readerId) {
        findings.push({ ...base, problem: 'self', severity: 'error' });
      } else if (processorOf.has(target)) {
        findings.push({
          ...base,
          problem: 'map_processor',
          severity: 'error',
          step: label(processorOf.get(target)!),
        });
      } else if (descendants.has(target)) {
        findings.push({ ...base, problem: 'downstream', severity: 'error', step: label(target) });
      } else if (!ancestors.has(target) && target !== processorOf.get(readerId)) {
        findings.push({
          ...base,
          problem: 'not_upstream',
          severity: 'warning',
          step: label(target),
        });
      }
    }
  }
  return findings;
}

/** The i18n key under `NODE_PANEL.REFERENCE` for each problem. */
export const REFERENCE_PROBLEM_KEY: Record<ReferenceProblem, string> = {
  prev: 'PREV',
  not_found: 'NOT_FOUND',
  self: 'SELF',
  map_processor: 'MAP_PROCESSOR',
  downstream: 'DOWNSTREAM',
  not_upstream: 'NOT_UPSTREAM',
};

/** How many `{{nodes.<alias>.…}}` references other steps hold, and in which steps. */
export function countReferences(
  alias: string,
  nodes: readonly ReferenceGraphNode[],
  exceptId: string
): { count: number; steps: string[] } {
  const escaped = alias.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(`\\{\\{\\s*nodes\\.${escaped}\\.`, 'g');
  let count = 0;
  const steps: string[] = [];
  for (const node of nodes) {
    if (node.id === exceptId) continue;
    let here = 0;
    for (const text of strings(values(node))) here += text.match(pattern)?.length ?? 0;
    if (here > 0) {
      count += here;
      steps.push(node.data.label);
    }
  }
  return { count, steps };
}
