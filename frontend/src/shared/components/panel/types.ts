/**
 * Shared types for the composable panel module.
 */

import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

/**
 * Descriptor for a single tab in a {@link TabbedSidePanel}.
 */
export interface PanelTabDescriptor {
  /** Stable, unique tab identifier (used for state + ARIA wiring) */
  id: string;
  /** Visible tab label */
  label: string;
  /** Icon component rendered above the label */
  icon: LucideIcon;
  /** Renders the tab's content when active */
  render: () => ReactNode;
  /** Optional accessible label override for the tab button */
  ariaLabel?: string;
}
