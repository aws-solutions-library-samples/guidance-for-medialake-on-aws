/**
 * The one way to read a pipeline's pinned `nodeType@version` pairs.
 *
 * Two shapes carry them and they must never disagree:
 *
 * - `nodeVersions` — the compact projection on the **list** document
 *   (`['transcribe@1.0.0']`). The list payload deliberately omits
 *   `configuration`, so this is the list's only source. Reading `configuration`
 *   there produced an always-empty set, which is why the node-update count chip
 *   could never appear on the pipelines list.
 * - `configuration.nodes` — present when a caller holds the full record (detail,
 *   canvas). Preferred when available because it is the live graph.
 *
 * Returns de-duplicated pairs with a stable `key` so callers can build a bulk
 * request and look a row up again without re-deriving the format.
 */
import type { Pipeline } from '../types';

export interface NodeVersionPair {
  nodeId: string;
  version: string;
  /** `${nodeId}@${version}` — matches the nodes update-availability ref key. */
  key: string;
}

/** Parse one `nodeType@version` projection entry; `null` when malformed. */
function parsePair(entry: unknown): NodeVersionPair | null {
  if (typeof entry !== 'string') return null;
  // `lastIndexOf` on purpose: a node id may itself contain '@', the version never
  // does, so the final separator is the only reliable split point.
  const at = entry.lastIndexOf('@');
  if (at <= 0 || at === entry.length - 1) return null;
  const nodeId = entry.slice(0, at);
  const version = entry.slice(at + 1);
  return { nodeId, version, key: `${nodeId}@${version}` };
}

/**
 * A pipeline's distinct pinned node versions.
 *
 * `configuration.nodes` wins when present (the live graph); otherwise the indexed
 * `nodeVersions` projection. A node missing either half is skipped — a
 * half-formed reference cannot be compared with a catalog version, and guessing
 * would surface a wrong "update available".
 */
export function pipelineNodeVersionPairs(pipeline: Pipeline): NodeVersionPair[] {
  const out: NodeVersionPair[] = [];
  const seen = new Set<string>();

  const nodes = pipeline.configuration?.nodes;
  if (nodes && nodes.length > 0) {
    for (const node of nodes) {
      if (!node.nodeType || !node.version) continue;
      const key = `${node.nodeType}@${node.version}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ nodeId: node.nodeType, version: node.version, key });
    }
    return out;
  }

  for (const entry of pipeline.nodeVersions ?? []) {
    const pair = parsePair(entry);
    if (!pair || seen.has(pair.key)) continue;
    seen.add(pair.key);
    out.push(pair);
  }
  return out;
}
