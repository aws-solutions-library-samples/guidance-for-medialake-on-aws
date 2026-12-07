import { useState, useCallback } from 'react';
import { SidebarState } from '@/types';

export function useSidebar(initialState: SidebarState = { left: false }) {
  const [sidebarState, setSidebarState] = useState<SidebarState>(initialState);

  const toggleSidebar = useCallback((side: keyof SidebarState) => {
    setSidebarState((prev) => ({
      ...prev,
      [side]: !prev[side],
    }));
  }, []);

  const closeSidebar = useCallback((side: keyof SidebarState) => {
    setSidebarState((prev) => ({
      ...prev,
      [side]: false,
    }));
  }, []);

  const openSidebar = useCallback((side: keyof SidebarState) => {
    setSidebarState((prev) => ({
      ...prev,
      [side]: true,
    }));
  }, []);

  const closeAllSidebars = useCallback(() => {
    setSidebarState({ left: false });
  }, []);

  return {
    sidebarState,
    toggleSidebar,
    closeSidebar,
    openSidebar,
    closeAllSidebars,
  };
}
