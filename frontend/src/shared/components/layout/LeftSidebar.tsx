/**
 * LeftSidebar — Settings side panel using the unified SidePanel component.
 *
 * Rendered as a fixed-position portal with grouped settings menu content
 * via `SettingsMenuContent`. Position is calculated relative to the icon
 * rail (`LeftMenuSidebar`).
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { SidePanel } from '@/shared/components/SidePanel';
import { SettingsMenuContent } from '@/features/config/components/SettingsMenuContent';
import {
  useLeftMenuSidebarWidth,
  useLeftSidebarWidth,
  useLayoutActions,
} from '@/stores/layoutStore';

// Re-export the shared menu item type for backward compatibility
export type { SettingsMenuItem as SidebarMenuItem } from '@/features/config/components/SettingsMenuContent';

export interface LeftSidebarProps {
  isOpen?: boolean;
  onClose?: () => void;
  title?: string;
  menuItems?: Array<{
    id: string;
    label: string;
    icon: React.ComponentType<{ className?: string }>;
    path: string;
    description?: string;
    permission?: { action: string; subject: string };
  }>;
}

export function LeftSidebar({ isOpen = false, title = 'Menu', menuItems = [] }: LeftSidebarProps) {
  const { t } = useI18n(['common', 'settings']);

  // Track whether the user has manually collapsed the panel.
  // When isOpen transitions from false→true, we reset to expanded.
  // We use a key-based reset pattern: when isOpen changes to true,
  // the collapsed state resets because we derive it from isOpen.
  const [isCollapsed, setIsCollapsed] = useState(false);
  const [prevIsOpen, setPrevIsOpen] = useState(isOpen);

  // React pattern: derive state from props without effects
  if (isOpen !== prevIsOpen) {
    setPrevIsOpen(isOpen);
    if (isOpen) {
      setIsCollapsed(false);
    }
  }

  const isExpanded = isOpen && !isCollapsed;

  // Zustand store — state selectors (atomic)
  const leftMenuSidebarWidth = useLeftMenuSidebarWidth();
  const leftSidebarWidth = useLeftSidebarWidth();

  // Zustand store — actions (single stable reference)
  const { setLeftSidebarWidth } = useLayoutActions();

  // Don't render anything when the sidebar is not visible
  if (!isOpen) {
    return null;
  }

  return (
    <SidePanel
      isOpen={isExpanded}
      onToggle={() => setIsCollapsed((prev) => !prev)}
      width={leftSidebarWidth}
      onWidthChange={setLeftSidebarWidth}
      minWidth={200}
      maxWidth={500}
      defaultWidth={240}
      position="fixed"
      side="left"
      resizable
      portal
      elevated
      leftOffset={leftMenuSidebarWidth + 10}
      topOffset="calc(var(--shell-top, 48px) + 2rem)"
      height="calc(100vh - var(--shell-top, 48px) - 2rem - 1.25rem)"
      ariaLabel={title}
    >
      {menuItems.length > 0 ? (
        <SettingsMenuContent menuItems={menuItems} />
      ) : (
        <div className="text-center py-8 text-sm text-text-secondary">
          {t('EMPTY.NO_MENU_ITEMS')}
        </div>
      )}
    </SidePanel>
  );
}
