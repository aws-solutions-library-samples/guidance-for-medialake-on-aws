/**
 * Navigation tree — the collections hierarchy as a virtualized, drag-and-drop tree.
 *
 * `react-arborist` types are contained to this feature: only `NavigationTree.tsx`
 * imports the library, and everything else works in domain terms. Consumers get a
 * component and the domain store, never a tree API.
 */

export { TreePanel } from './TreePanel';
export type { TreePanelProps } from './TreePanel';
export { NavigationTree } from './NavigationTree';
export type { NavigationTreeHandlers } from './NavigationTree';
export type { NavigationTreeProps } from './NavigationTree';

export { useTreeStore } from './tree-store';
export type { NodeId, TreeNodeEntity, TreeState } from './tree-store';

export { useTreeCommands, toEntity } from './tree-commands';
export { useRevealNode, useTreeRoots, useLoadChildren, useRefreshTree } from './tree-selectors';

// Exported for tests and for any future picker that needs the same rules.
export { validateMove, planFromDrop, TREE_DISPLAY_LIMIT } from './tree-dnd-policy';
export type { MovePlan, ValidationResult } from './tree-dnd-policy';
export { projectTree, ancestorsOf, isSelfOrDescendant } from './tree-model';
