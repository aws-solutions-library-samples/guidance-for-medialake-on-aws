/**
 * MetadataSection Component
 *
 * Thin backwards-compatible wrapper around the shared {@link PanelSection}.
 * The collapsible-section implementation now lives in
 * `@/shared/components/panel` so the asset-detail panels and the shared panel
 * system share a single component. This wrapper preserves the original
 * `MetadataSection` API used by existing metadata components.
 *
 * @requirements 9.1, 9.3
 */

import type { ReactNode } from 'react';
import { PanelSection } from '@/shared/components/panel';

export interface MetadataSectionProps {
  /** Section title */
  title: string;
  /** Whether the section is initially expanded */
  defaultExpanded?: boolean;
  /** Section content */
  children: ReactNode;
  /** Optional icon to display before title */
  icon?: ReactNode;
  /** Optional className for additional styling */
  className?: string;
  /** Nesting level for indentation (0 = top level) */
  level?: number;
  /** Optional id for ARIA labeling */
  id?: string;
}

export function MetadataSection({
  title,
  defaultExpanded = true,
  children,
  icon,
  className,
  level = 0,
  id,
}: MetadataSectionProps) {
  return (
    <PanelSection
      title={title}
      defaultExpanded={defaultExpanded}
      icon={icon}
      className={className}
      level={level}
      id={id}
    >
      {children}
    </PanelSection>
  );
}
