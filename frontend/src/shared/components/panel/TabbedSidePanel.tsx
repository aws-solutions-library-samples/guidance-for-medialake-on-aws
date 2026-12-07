/**
 * TabbedSidePanel — A {@link SidePanel} with a {@link PanelTabBar} header.
 *
 * Composes (does not modify) the shared `SidePanel` shell: the collapse rail,
 * drag-resize, width persistence, positioning, and glassmorphism all come from
 * `SidePanel`. This component slots a tab-button header into the panel header
 * and renders the active tab's content in an ARIA `tabpanel` body.
 *
 * Fully controlled: the parent owns `isOpen`, `width`, and `activeTab` so they
 * can be persisted (e.g. in a store).
 */

import { memo, useId, type ReactNode } from 'react';
import {
  SidePanel,
  type SidePanelPosition,
  type SidePanelSide,
} from '@/shared/components/SidePanel';
import { PanelTabBar } from './PanelTabBar';
import { getPanelTabId, getPanelTabPanelId } from './tabIds';
import type { PanelTabDescriptor } from './types';

export interface TabbedSidePanelProps {
  /** Tabs rendered in the header and used to resolve active content */
  tabs: PanelTabDescriptor[];
  /** Active tab id (controlled) */
  activeTab: string;
  /** Called with the id of a newly selected tab */
  onTabChange: (id: string) => void;
  /** Accessible label for the tablist */
  tablistLabel: string;
  /** Optional title rendered above the tab bar */
  title?: ReactNode;

  /** Whether the panel is expanded */
  isOpen: boolean;
  /** Toggle callback */
  onToggle: () => void;
  /** Current width in pixels */
  width?: number;
  /** Width change callback for resize */
  onWidthChange?: (width: number) => void;
  /** Minimum width in pixels */
  minWidth?: number;
  /** Maximum width in pixels */
  maxWidth?: number;
  /** Default width if width prop not provided */
  defaultWidth?: number;
  /** Which side the panel is on */
  side?: SidePanelSide;
  /** Positioning mode */
  position?: SidePanelPosition;
  /** Whether the panel can be resized */
  resizable?: boolean;
  /** Fill the containing row without changing the persisted desktop width. */
  fillWidth?: boolean;
  /** Whether to use elevated surface styling */
  elevated?: boolean;
  /** Accessibility label for the panel region */
  ariaLabel?: string;
  /** Short visible label shown on the collapsed rail. */
  collapsedLabel?: string;
  /** Additional CSS classes forwarded to the panel */
  className?: string;
  /** Explicit id prefix for tab/tabpanel wiring (auto-generated otherwise) */
  idPrefix?: string;
}

export const TabbedSidePanel = memo(function TabbedSidePanel({
  tabs,
  activeTab,
  onTabChange,
  tablistLabel,
  title,
  isOpen,
  onToggle,
  width,
  onWidthChange,
  minWidth,
  maxWidth,
  defaultWidth,
  side = 'right',
  position = 'inline',
  resizable = true,
  fillWidth = false,
  elevated = true,
  ariaLabel,
  collapsedLabel,
  className,
  idPrefix: providedIdPrefix,
}: TabbedSidePanelProps) {
  const generatedId = useId();
  const idPrefix = providedIdPrefix ?? generatedId;

  // Resolve the active descriptor defensively so a stale id never blanks the
  // panel — fall back to the first tab.
  const activeDescriptor = tabs.find((tab) => tab.id === activeTab) ?? tabs[0];
  const resolvedActiveId = activeDescriptor?.id ?? '';

  return (
    <SidePanel
      position={position}
      side={side}
      isOpen={isOpen}
      onToggle={onToggle}
      width={width}
      onWidthChange={onWidthChange}
      minWidth={minWidth}
      maxWidth={maxWidth}
      defaultWidth={defaultWidth}
      resizable={resizable}
      fillWidth={fillWidth}
      elevated={elevated}
      ariaLabel={ariaLabel}
      collapsedLabel={collapsedLabel}
      className={className}
      header={
        <div>
          {title != null && <div className="px-4 pt-3">{title}</div>}
          <PanelTabBar
            tabs={tabs}
            activeTab={resolvedActiveId}
            onTabChange={onTabChange}
            ariaLabel={tablistLabel}
            idPrefix={idPrefix}
          />
        </div>
      }
    >
      {activeDescriptor && (
        <div
          role="tabpanel"
          id={getPanelTabPanelId(idPrefix, resolvedActiveId)}
          aria-labelledby={getPanelTabId(idPrefix, resolvedActiveId)}
          tabIndex={0}
          className="p-3 focus-visible:outline-none"
        >
          {activeDescriptor.render()}
        </div>
      )}
    </SidePanel>
  );
});
