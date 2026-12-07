/**
 * The `{{nodes.<alias>.output.<path>}}` reference — how one node reads another's
 * output — and which paths of a real output can be referenced at all.
 *
 * Mirrors the runtime resolver (`node_variable_resolver.py`) exactly, because a
 * reference the UI offers but the runtime cannot resolve is worse than none:
 *   - a path is dot-separated dict keys, each `[A-Za-z0-9_]+` (`_NODES_PATTERN`);
 *   - there is no list indexing — a list is referenced whole;
 *   - `output.json` is read as `raw.data` when it has a `data` key, else `raw`.
 */

const SEGMENT = /^[A-Za-z0-9_]+$/;

/** The reference another node uses to read `path` from `alias`'s output. */
export function nodeReference(alias: string, path: string): string {
  return `{{nodes.${alias}.output.${path}}}`;
}

export type ReferenceableType = 'string' | 'number' | 'boolean' | 'object' | 'array' | 'null';

export interface ReferenceablePath {
  path: string;
  type: ReferenceableType;
  /** A short, display-only rendering of the value this run produced. */
  sample: string;
}

function typeOf(v: unknown): ReferenceableType {
  if (v === null || v === undefined) return 'null';
  if (Array.isArray(v)) return 'array';
  const t = typeof v;
  return t === 'string' || t === 'number' || t === 'boolean' ? t : 'object';
}

function sampleOf(v: unknown): string {
  const t = typeOf(v);
  if (t === 'array') return `[${(v as unknown[]).length}]`;
  if (t === 'object') return `{${Object.keys(v as object).length}}`;
  const s = t === 'string' ? JSON.stringify(v) : String(v);
  return s.length > 60 ? `${s.slice(0, 59)}…` : s;
}

/**
 * Every path of `output` another node can reference, parents before children.
 * Keys the resolver cannot address are skipped along with everything under them.
 */
export function referenceablePaths(
  output: unknown,
  { maxDepth = 4, limit = 80 }: { maxDepth?: number; limit?: number } = {}
): ReferenceablePath[] {
  let root: unknown = output;
  if (root && typeof root === 'object' && !Array.isArray(root) && 'data' in root) {
    root = (root as Record<string, unknown>).data;
  }
  const out: ReferenceablePath[] = [];
  const walk = (value: unknown, prefix: string, depth: number) => {
    if (typeOf(value) !== 'object' || depth > maxDepth) return;
    for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
      if (out.length >= limit) return;
      if (!SEGMENT.test(key)) continue;
      const path = prefix ? `${prefix}.${key}` : key;
      out.push({ path, type: typeOf(child), sample: sampleOf(child) });
      walk(child, path, depth + 1);
    }
  };
  walk(root, '', 1);
  return out;
}
