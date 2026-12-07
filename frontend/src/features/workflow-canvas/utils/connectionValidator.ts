/**
 * Connection Validator — Type-aware connection validation for the workflow canvas.
 *
 * Determines whether a proposed connection between two node handles is type-compatible,
 * enforces max-connection limits, and provides compatible-handle sets for visual feedback
 * during drag operations.
 */

import type { Connection, Edge } from '@xyflow/react';
import type { HandleConfig, NodeData } from '../types';

/**
 * Minimal node shape used by the validator.
 * Compatible with the WorkflowNode defined in workflowStore.
 */
export interface WorkflowNode {
  id: string;
  type: string;
  position: { x: number; y: number };
  data: NodeData;
}

/**
 * Supertype relationships: media encompasses image, video, audio.
 * A connection from media→image (or image→media) is valid.
 */
export const SUPERTYPE_MAP: Record<string, Set<string>> = {
  media: new Set(['image', 'video', 'audio']),
};

/**
 * Restricted types only connect to themselves or 'any'.
 * trigger and error cannot connect to arbitrary types.
 */
export const RESTRICTED_TYPES = new Set(['trigger', 'error']);

/**
 * Check if a single source→target type pair is compatible
 * according to the data type hierarchy.
 *
 * Rules (evaluated in order):
 *   1. Exact match → true
 *   2. Either is 'any' → true (universal compatibility)
 *   3. Source is supertype of target → true
 *   4. Target is supertype of source → true (bidirectional)
 *   5. Either is restricted → false
 *   6. Otherwise → false
 */
export function pairCompatible(source: string, target: string): boolean {
  // Rule 1: Exact match
  if (source === target) return true;

  // Rule 2: Universal compatibility
  if (source === 'any' || target === 'any') return true;

  // Rule 3: Supertype → subtype (e.g., media → image)
  if (source in SUPERTYPE_MAP && SUPERTYPE_MAP[source].has(target)) return true;

  // Rule 4: Subtype → supertype (e.g., image → media)
  if (target in SUPERTYPE_MAP && SUPERTYPE_MAP[target].has(source)) return true;

  // Rule 5: Restricted types only match themselves or 'any' (already handled above)
  if (RESTRICTED_TYPES.has(source) || RESTRICTED_TYPES.has(target)) return false;

  // Rule 6: All other distinct types are incompatible
  return false;
}

/**
 * Check if any source type is compatible with any target type.
 * Empty arrays are treated as ['any'] for backward compatibility.
 */
export function areTypesCompatible(sourceTypes: string[], targetTypes: string[]): boolean {
  const effectiveSource = sourceTypes.length === 0 ? ['any'] : sourceTypes;
  const effectiveTarget = targetTypes.length === 0 ? ['any'] : targetTypes;

  for (const s of effectiveSource) {
    for (const t of effectiveTarget) {
      if (pairCompatible(s, t)) return true;
    }
  }

  return false;
}

/**
 * Full connection validation including self-connection check, handle lookup,
 * max-connections enforcement, and type compatibility.
 */
/** Why a connection was refused — the same rules `isValidConnection` applies, named. */
export type ConnectionRejection =
  | { kind: 'self' }
  | { kind: 'unknown' }
  | {
      kind: 'full';
      targetLabel: string;
      max: number;
    }
  | {
      kind: 'type';
      targetLabel: string;
      expected: string[];
      got: string[];
    };

/**
 * Validate a connection and say WHY it fails. `null` means it is allowed.
 *
 * The UI used to answer only yes/no, so a rejected drag snapped back with no
 * explanation. Every rule here already knew the reason; this returns it.
 */
export function explainConnection(
  connection: Connection,
  nodes: WorkflowNode[],
  edges: Edge[]
): ConnectionRejection | null {
  // Step 1: Prevent self-connections
  if (connection.source === connection.target) return { kind: 'self' };

  // Step 2: Find source and target nodes
  const sourceNode = nodes.find((n) => n.id === connection.source);
  const targetNode = nodes.find((n) => n.id === connection.target);
  if (!sourceNode || !targetNode) return { kind: 'unknown' };

  // Step 3: Build complete output list (static + dynamic outputs)
  const allOutputs: HandleConfig[] = [...sourceNode.data.config.outputs];
  if (sourceNode.data.dynamicOutputs) {
    for (const dynOut of sourceNode.data.dynamicOutputs) {
      allOutputs.push({
        id: dynOut.id,
        type: 'output',
        label: dynOut.label,
        dataTypes: ['any'],
      });
    }
  }

  // Step 4: Find specific source output and target input handles
  const sourceOutput = allOutputs.find((h) => h.id === connection.sourceHandle);
  const targetInput = targetNode.data.config.inputs.find((h) => h.id === connection.targetHandle);
  if (!sourceOutput || !targetInput) return { kind: 'unknown' };

  // Step 5: Check maxConnections limit on target input
  const maxConn = targetInput.maxConnections ?? -1;
  if (maxConn !== -1) {
    const existingCount = edges.filter(
      (e) => e.target === connection.target && e.targetHandle === connection.targetHandle
    ).length;
    if (existingCount >= maxConn) {
      return { kind: 'full', targetLabel: targetInput.label ?? targetInput.id, max: maxConn };
    }
  }

  // Step 6: Type compatibility
  const sourceTypes = sourceOutput.dataTypes ?? ['any'];
  const targetTypes = targetInput.dataTypes ?? ['any'];
  if (!areTypesCompatible(sourceTypes, targetTypes)) {
    return {
      kind: 'type',
      targetLabel: targetInput.label ?? targetInput.id,
      expected: targetTypes,
      got: sourceTypes,
    };
  }
  return null;
}

export function isValidConnection(
  connection: Connection,
  nodes: WorkflowNode[],
  edges: Edge[]
): boolean {
  return explainConnection(connection, nodes, edges) === null;
}

/**
 * Compute the set of compatible target handles for visual highlighting
 * during a connection drag operation.
 *
 * Returns a Set of "nodeId-handleId" strings for all compatible input handles
 * on nodes other than the source node.
 */
export function getCompatibleTargetHandles(
  sourceNodeId: string,
  sourceHandleId: string,
  nodes: WorkflowNode[]
): Set<string> {
  const result = new Set<string>();

  // Find source node
  const sourceNode = nodes.find((n) => n.id === sourceNodeId);
  if (!sourceNode) return result;

  // Build complete output list (static + dynamic)
  const allOutputs: HandleConfig[] = [...sourceNode.data.config.outputs];
  if (sourceNode.data.dynamicOutputs) {
    for (const dynOut of sourceNode.data.dynamicOutputs) {
      allOutputs.push({
        id: dynOut.id,
        type: 'output',
        label: dynOut.label,
        dataTypes: ['any'],
      });
    }
  }

  // Find the specific source output handle
  const sourceOutput = allOutputs.find((h) => h.id === sourceHandleId);
  if (!sourceOutput) return result;

  const sourceTypes = sourceOutput.dataTypes ?? ['any'];

  // Check each other node's input handles for compatibility
  for (const node of nodes) {
    if (node.id === sourceNodeId) continue;

    for (const input of node.data.config.inputs) {
      const targetTypes = input.dataTypes ?? ['any'];
      if (areTypesCompatible(sourceTypes, targetTypes)) {
        result.add(`${node.id}-${input.id}`);
      }
    }
  }

  return result;
}
