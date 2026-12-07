/**
 * useRedeployDetection — detect when the current canvas diverges from the
 * last deployed manifest and a redeploy is needed.
 *
 * Computes stable SHA-256 hashes over the current nodes/edges (graph) and
 * node configurations (config), then compares against the manifest hashes
 * returned by `GET pipelines/{id}` and stored in the deployment slice.
 *
 * Runs synchronously on every call since the canvas is not large enough to
 * warrant async hashing, but returns a `Promise<void>`-free API so callers
 * can use the flag directly from render.
 */

import { useMemo } from 'react';
import type { Edge } from '@xyflow/react';
import { useWorkflowNodes, useWorkflowEdges, useResourceManifest, useHasChanges } from '../store';
import type { NodeData } from '../types';

// Types

/** Minimal shape the canvas stores for each node. */
interface CanvasNodeLike {
  id: string;
  type?: string;
  position?: { x: number; y: number };
  data: NodeData;
}

export interface UseRedeployDetectionResult {
  /** True when current hashes differ from the last deployed manifest. */
  needsRedeploy: boolean;
  /** Current graph hash (hex). Empty string when canvas is empty. */
  currentGraphHash: string;
  /** Current config hash (hex). */
  currentConfigHash: string;
  /** The manifest's stored graph hash (null when never deployed). */
  deployedGraphHash: string | null;
  /** The manifest's stored config hash (null when never deployed). */
  deployedConfigHash: string | null;
}

// Pure helpers (exported for testing)

/**
 * Stable JSON stringify — sorts object keys recursively so that logically
 * equivalent objects produce identical strings regardless of insertion order.
 */
export function stableStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((v) => stableStringify(v)).join(',')}]`;
  }
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stableStringify(record[k])}`).join(',')}}`;
}

/**
 * Synchronous FNV-1a 32-bit hash — returns an 8-char hex string.
 *
 * This is used only as a client-side fingerprint to detect divergence
 * against the backend's canonical SHA-256 manifest hashes. The backend
 * comparison happens via `GET pipelines/{id}` which always reports the
 * authoritative `has_changes` flag. The client hash only needs to be
 * stable and collision-resistant enough to avoid false "clean" states —
 * it does not need to match the backend's hashing algorithm.
 *
 * We avoid `crypto.subtle.digest` because it is async and this check
 * runs every render; an FNV-1a is fast enough for graphs of ≤ 1000 nodes.
 */
export function fnv1aHex(input: string): string {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i);
    hash = (hash + ((hash << 1) + (hash << 4) + (hash << 7) + (hash << 8) + (hash << 24))) >>> 0;
  }
  return hash.toString(16).padStart(8, '0');
}

/**
 * Project nodes to the subset that defines the pipeline graph identity:
 * `{ id, type, nodeId, version, alias? }`. Position and transient UI state
 * are excluded so that simply moving a node on the canvas does NOT flag
 * the pipeline as needing redeploy.
 */
export function projectGraphNodes(nodes: CanvasNodeLike[]): Array<Record<string, unknown>> {
  return nodes
    .map((n) => ({
      id: n.id,
      type: n.type ?? null,
      nodeId: n.data?.nodeId ?? null,
      version: n.data?.version ?? null,
      alias: (n.data as { alias?: string } | undefined)?.alias ?? null,
    }))
    .sort((a, b) => a.id.localeCompare(b.id));
}

/** Project edges to source/target/handle identity only. */
export function projectGraphEdges(edges: Edge[]): Array<Record<string, unknown>> {
  return edges
    .map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      sourceHandle: e.sourceHandle ?? null,
      targetHandle: e.targetHandle ?? null,
    }))
    .sort((a, b) => String(a.id).localeCompare(String(b.id)));
}

/** Project nodes to just their field values (configuration identity). */
export function projectNodeConfigs(nodes: CanvasNodeLike[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const node of nodes) {
    out[node.id] = node.data?.fieldValues ?? {};
  }
  return out;
}

/** Canonical graph hash. Empty input → empty string (no graph yet). */
export function computeGraphHash(nodes: CanvasNodeLike[], edges: Edge[]): string {
  if (nodes.length === 0 && edges.length === 0) return '';
  const payload = stableStringify({
    nodes: projectGraphNodes(nodes),
    edges: projectGraphEdges(edges),
  });
  return fnv1aHex(payload);
}

/** Canonical config hash. Empty input → empty string. */
export function computeConfigHash(nodes: CanvasNodeLike[]): string {
  if (nodes.length === 0) return '';
  return fnv1aHex(stableStringify(projectNodeConfigs(nodes)));
}

// Hook

/**
 * Hook variant used by the canvas (reads current nodes/edges from the
 * workflow store and the deployed manifest from the deployment slice).
 */
export function useRedeployDetection(pipelineId: string): UseRedeployDetectionResult {
  const nodes = useWorkflowNodes();
  const edges = useWorkflowEdges();
  const manifest = useResourceManifest(pipelineId);
  // Server-authoritative "saved config differs from deployed" flag. This is the
  // real signal: the client CANNOT reproduce it, because the deployed manifest
  // hashes are SHA-256 over the backend's domain projection while the client
  // hashes FNV-1a over a different shape — comparing them never matched. The
  // backend computes `has_changes` in GET /pipelines/{id}; we consume it here.
  const serverHasChanges = useHasChanges(pipelineId);

  return useMemo(() => {
    // Client-side hashes retained for the returned fingerprints (used by tests
    // and diagnostics), but they no longer drive needsRedeploy.
    const currentGraphHash = computeGraphHash(nodes as CanvasNodeLike[], edges);
    const currentConfigHash = computeConfigHash(nodes as CanvasNodeLike[]);
    const deployedGraphHash = manifest?.graph_hash ?? null;
    const deployedConfigHash = manifest?.config_hash ?? null;

    return {
      needsRedeploy: serverHasChanges,
      currentGraphHash,
      currentConfigHash,
      deployedGraphHash,
      deployedConfigHash,
    };
  }, [nodes, edges, manifest, serverHasChanges]);
}

/**
 * Pure variant — same detection logic without reading from stores.
 * Useful for tests and for composing into other hooks.
 */
export function detectRedeployNeeded(
  nodes: CanvasNodeLike[],
  edges: Edge[],
  deployedGraphHash: string | null,
  deployedConfigHash: string | null
): UseRedeployDetectionResult {
  const currentGraphHash = computeGraphHash(nodes, edges);
  const currentConfigHash = computeConfigHash(nodes);
  const hasDeployed = !!deployedGraphHash && !!deployedConfigHash;
  const needsRedeploy =
    hasDeployed &&
    (currentGraphHash !== deployedGraphHash || currentConfigHash !== deployedConfigHash);
  return {
    needsRedeploy,
    currentGraphHash,
    currentConfigHash,
    deployedGraphHash,
    deployedConfigHash,
  };
}
