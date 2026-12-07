import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';

export interface SidebarContent {
  title: string;
  menuItems: Array<{
    id: string;
    label: string;
    icon: React.ComponentType<{ className?: string }>;
    path: string;
    description?: string;
  }>;
}

interface LayoutState {
  // Left menu sidebar (icon bar)
  leftMenuSidebarWidth: number;
  activeRoute: string;
  activeParentSection: string | null;

  // Dynamic left sidebar (settings, etc.)
  isLeftSidebarOpen: boolean;
  leftSidebarContent: SidebarContent | null;
  leftSidebarWidth: number;
  activeLeftSidebarItem: string | null;

  // Secondary menu (workflows, collections, etc.)
  activeSecondaryMenu: string | null;

  // Command palette
  isCommandPaletteOpen: boolean;
}

interface LayoutActions {
  // Left menu sidebar
  setLeftMenuSidebarWidth: (width: number) => void;
  setActiveRoute: (route: string) => void;
  setActiveParentSection: (section: string | null) => void;

  // Dynamic left sidebar
  openLeftSidebar: (content: SidebarContent) => void;
  closeLeftSidebar: () => void;
  toggleLeftSidebar: () => void;
  setLeftSidebarWidth: (width: number) => void;
  setActiveLeftSidebarItem: (itemId: string | null) => void;

  // Secondary menu
  setActiveSecondaryMenu: (menuId: string | null) => void;

  // Command palette
  openCommandPalette: () => void;
  closeCommandPalette: () => void;
  toggleCommandPalette: () => void;

  // Utility
  closeAllSidebars: () => void;
}

// Internal store - not exported directly
const useLayoutStore = create<LayoutState & { actions: LayoutActions }>()(
  subscribeWithSelector((set, get) => ({
    // Initial state
    leftMenuSidebarWidth: 70,
    activeRoute: '/',
    activeParentSection: null,
    isLeftSidebarOpen: false,
    leftSidebarContent: null,
    leftSidebarWidth: 240,
    activeLeftSidebarItem: null,
    activeSecondaryMenu: null,
    isCommandPaletteOpen: false,

    // Actions namespace - single stable reference
    actions: {
      setLeftMenuSidebarWidth: (width) => set({ leftMenuSidebarWidth: width }),
      setActiveRoute: (route) => set({ activeRoute: route }),
      setActiveParentSection: (section) => set({ activeParentSection: section }),

      openLeftSidebar: (content) =>
        set({
          isLeftSidebarOpen: true,
          leftSidebarContent: content,
          activeSecondaryMenu: null,
        }),

      closeLeftSidebar: () =>
        set({
          isLeftSidebarOpen: false,
          leftSidebarContent: null,
          activeLeftSidebarItem: null,
        }),

      toggleLeftSidebar: () =>
        set((state) => ({
          isLeftSidebarOpen: !state.isLeftSidebarOpen,
          leftSidebarContent: !state.isLeftSidebarOpen ? state.leftSidebarContent : null,
        })),

      setLeftSidebarWidth: (width) => set({ leftSidebarWidth: width }),
      setActiveLeftSidebarItem: (itemId) => set({ activeLeftSidebarItem: itemId }),

      setActiveSecondaryMenu: (menuId) =>
        set({
          activeSecondaryMenu: menuId,
          isLeftSidebarOpen: menuId ? false : get().isLeftSidebarOpen,
        }),

      openCommandPalette: () => set({ isCommandPaletteOpen: true }),
      closeCommandPalette: () => set({ isCommandPaletteOpen: false }),
      toggleCommandPalette: () =>
        set((state) => ({ isCommandPaletteOpen: !state.isCommandPaletteOpen })),

      closeAllSidebars: () =>
        set({
          isLeftSidebarOpen: false,
          leftSidebarContent: null,
          activeLeftSidebarItem: null,
          activeSecondaryMenu: null,
          isCommandPaletteOpen: false,
        }),
    },
  }))
);

// PUBLIC API - Atomic Selectors (Exported Custom Hooks)

// State selectors - atomic and stable
export const useIsLeftSidebarOpen = () => useLayoutStore((state) => state.isLeftSidebarOpen);
export const useLeftSidebarContent = () => useLayoutStore((state) => state.leftSidebarContent);
export const useLeftSidebarWidth = () => useLayoutStore((state) => state.leftSidebarWidth);
export const useLeftMenuSidebarWidth = () => useLayoutStore((state) => state.leftMenuSidebarWidth);
export const useActiveSecondaryMenu = () => useLayoutStore((state) => state.activeSecondaryMenu);
export const useActiveRoute = () => useLayoutStore((state) => state.activeRoute);
export const useActiveLeftSidebarItem = () =>
  useLayoutStore((state) => state.activeLeftSidebarItem);
export const useActiveParentSection = () => useLayoutStore((state) => state.activeParentSection);
export const useIsCommandPaletteOpen = () => useLayoutStore((state) => state.isCommandPaletteOpen);

// Actions selector - single stable reference for all actions
export const useLayoutActions = () => useLayoutStore((state) => state.actions);
