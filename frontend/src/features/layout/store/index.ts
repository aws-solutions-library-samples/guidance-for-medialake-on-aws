/**
 * Layout Feature - Client State Management
 *
 * This store manages UI-related client state for the layout system.
 * Server state (if any) should be managed with React Query.
 */

// Re-export the existing layoutStore with proper organization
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
} from '@/stores/layoutStore';

export type { SidebarContent } from '@/stores/layoutStore';
