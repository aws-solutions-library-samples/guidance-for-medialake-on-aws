/**
 * Composable panel module barrel export.
 *
 * A shared, reusable side-panel system: a tab-button header ({@link PanelTabBar})
 * composed onto the {@link SidePanel} shell ({@link TabbedSidePanel}), plus a
 * polished collapsible section system ({@link PanelSection},
 * {@link PanelSubSection}) and a read-only {@link SpecGrid}.
 */

export { PanelSection } from './PanelSection';
export type { PanelSectionProps } from './PanelSection';

export { PanelSubSection } from './PanelSubSection';
export type { PanelSubSectionProps } from './PanelSubSection';

export { SpecGrid } from './SpecGrid';
export type { SpecGridProps, SpecGridItem } from './SpecGrid';

export { PanelTabBar } from './PanelTabBar';
export type { PanelTabBarProps } from './PanelTabBar';

export { PanelCollectionRow } from './PanelCollectionRow';
export type { PanelCollectionRowProps } from './PanelCollectionRow';

export { PanelSectionToolbar, ALL_CHIP_ID } from './PanelSectionToolbar';
export type { PanelSectionToolbarProps, PanelToolbarChip } from './PanelSectionToolbar';

export { useDisclosureCommand, useDisclosureCommander } from './useDisclosureCommand';
export type { DisclosureCommand } from './useDisclosureCommand';

export { getPanelTabId, getPanelTabPanelId } from './tabIds';

export { TabbedSidePanel } from './TabbedSidePanel';
export type { TabbedSidePanelProps } from './TabbedSidePanel';

export type { PanelTabDescriptor } from './types';
