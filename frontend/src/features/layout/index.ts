/**
 * Layout Feature - Public Exports
 *
 * This module exports all public hooks and types
 * for the layout feature.
 */

// Store
export {
  useIsLeftSidebarOpen,
  useLeftSidebarContent,
  useLeftSidebarWidth,
  useLeftMenuSidebarWidth,
  useActiveSecondaryMenu,
  useActiveRoute,
  useActiveLeftSidebarItem,
  useActiveParentSection,
  useIsCommandPaletteOpen,
  useLayoutActions,
} from './store';

// Types
export type { SidebarContent } from './store';
