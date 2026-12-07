/**
 * NodeSettingsContext — lets a canvas node request that its settings panel be
 * opened, without each node holding a reference to the parent's modal state.
 *
 * WorkflowCanvas provides the implementation; AINode consumes it (e.g. from a
 * gear button). Falls back to a no-op when used outside the provider so the
 * node stays render-safe in isolation (Storybook, tests).
 */

import { createContext, useContext } from 'react';

export interface NodeSettingsTarget {
  /** React Flow node instance ID (the placed node whose settings are edited). */
  instanceId: string;
  /** Catalog node definition ID. */
  nodeId: string;
  /** Pinned node version. */
  version: string;
}

export interface NodeSettingsContextValue {
  openNodeSettings: (target: NodeSettingsTarget) => void;
}

export const NodeSettingsContext = createContext<NodeSettingsContextValue | null>(null);

export function useNodeSettings(): NodeSettingsContextValue {
  return useContext(NodeSettingsContext) ?? { openNodeSettings: () => {} };
}
