/**
 * ViewModeToggle — Page-independent configuration component for switching
 * between grid, grid-compact, list, and table view modes.
 *
 * Displays icons for all available view modes and updates
 * cardPreferencesStore on selection.
 *
 * Requirements: 10.5, 10.6, 10.7
 */

import { useI18n } from '@/i18n';
import { ToggleButton, ToggleButtonGroup } from '@/shared/components/ui/primitives';
import {
  useViewMode,
  useCardPreferencesActions,
  type ViewMode,
} from '@/stores/cardPreferencesStore';
import { LayoutGrid, Grid3x3, List, Table2 } from 'lucide-react';
import { clsx } from 'clsx';
import type { ReactNode } from 'react';

// Types

export interface ViewModeToggleProps {
  className?: string;
  availableModes?: ViewMode[];
}

// Constants

const ALL_MODES: ViewMode[] = ['grid', 'grid-compact', 'list', 'table'];

const MODE_ICONS: Record<ViewMode, ReactNode> = {
  grid: <LayoutGrid className="h-4 w-4" />,
  'grid-compact': <Grid3x3 className="h-4 w-4" />,
  list: <List className="h-4 w-4" />,
  table: <Table2 className="h-4 w-4" />,
};

const MODE_LABEL_KEYS: Record<ViewMode, string> = {
  grid: 'VIEW_MODE.GRID',
  'grid-compact': 'VIEW_MODE.GRID_COMPACT',
  list: 'VIEW_MODE.LIST',
  table: 'VIEW_MODE.TABLE',
};

// ViewModeToggle

export function ViewModeToggle({ className, availableModes }: ViewModeToggleProps) {
  const { t } = useI18n('common');
  const viewMode = useViewMode();
  const { setViewMode } = useCardPreferencesActions();

  const modes = availableModes ?? ALL_MODES;

  return (
    <div
      data-testid="view-mode-toggle"
      role="group"
      aria-label={t('ACCESSIBILITY.VIEW_MODE_TOGGLE')}
    >
      <ToggleButtonGroup className={clsx(className)}>
        {modes.map((mode) => (
          <ToggleButton
            key={mode}
            isSelected={viewMode === mode}
            onChange={() => setViewMode(mode)}
            size="sm"
            aria-label={t(MODE_LABEL_KEYS[mode])}
            data-testid={`view-mode-${mode}`}
          >
            {MODE_ICONS[mode]}
          </ToggleButton>
        ))}
      </ToggleButtonGroup>
    </div>
  );
}
