/**
 * ComparisonView
 *
 * Compare 2..4 permission sets side by side, per action category, on the shared
 * structured diff grid. What is domain-specific stays here: which sets can be
 * picked, the category tabs, and the ✓ / — glyph for a granted permission. What
 * is generic — the baseline toggle, changed-only filter, column reorder — comes
 * from the grid, the same controls the metadata version history uses.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { Surface, Chip, Tabs, TabList, Tab, TabPanel } from '@/shared/components/ui/primitives';
import { StructuredDiffGrid } from '@/shared/components/diff';
import clsx from 'clsx';
import { ACTION_CATEGORIES } from '../constants';
import {
  usePermissionSetComparison,
  type PermissionSetColumn,
} from '../hooks/usePermissionSetComparison';
import { parsePermissionString } from '../utils/permissionStringUtils';
import type { PermissionSet } from '../types';

const BAND_COLORS = [
  'bg-[var(--color-primary)]/15',
  'bg-success/15',
  'bg-warning/15',
  'bg-[var(--color-secondary)]/15',
];

interface ComparisonViewProps {
  permissionSets: PermissionSet[];
}

export function ComparisonView({ permissionSets }: ComparisonViewProps) {
  const { t } = useI18n(['permissions', 'common']);
  const { selectedIds, toggleSelection, versions, canAddMore } =
    usePermissionSetComparison(permissionSets);

  const activeSets = useMemo(
    () => permissionSets.filter((s) => s.status === 'active'),
    [permissionSets]
  );

  const renderHeader = (meta: PermissionSetColumn, index: number) => (
    <span className={clsx('rounded px-1.5 py-0.5 text-xs font-medium', BAND_COLORS[index])}>
      {meta.name}
    </span>
  );

  // Granted → ✓; anything else the grid shows as absent (—).
  const renderValue = (value: unknown) =>
    value === true ? (
      <span className="text-success">{t('common:SYMBOLS.CHECKMARK')}</span>
    ) : (
      <span className="text-[var(--color-text-secondary)]">—</span>
    );

  return (
    <div className="space-y-4">
      {/* Selection */}
      <Surface variant="card" className="p-4">
        <h3 className="mb-3 text-sm font-medium text-[var(--color-text)]">
          {t('COMPARISON.SELECT_SETS')}
        </h3>
        <div className="flex flex-wrap gap-2">
          {activeSets.map((ps) => {
            const isSelected = selectedIds.includes(ps.permissionSetId);
            const idx = selectedIds.indexOf(ps.permissionSetId);
            return (
              <Chip
                key={ps.permissionSetId}
                size="sm"
                className={clsx(
                  'cursor-pointer transition-colors',
                  isSelected
                    ? `${BAND_COLORS[idx] ?? BAND_COLORS[0]} border border-[var(--color-primary)]/40`
                    : 'bg-surface-variant border border-[var(--color-border)] hover:bg-[var(--surface-bg-hover)]',
                  !isSelected && !canAddMore && 'opacity-50 cursor-not-allowed'
                )}
                onClick={() => {
                  if (isSelected || canAddMore) toggleSelection(ps.permissionSetId);
                }}
              >
                {ps.name}
              </Chip>
            );
          })}
        </div>
      </Surface>

      {/* One grid per category tab, each a filtered view of the same comparison. */}
      {versions.length >= 2 && (
        <Surface variant="card">
          <Tabs defaultSelectedKey={ACTION_CATEGORIES[0].id}>
            <TabList aria-label={t('COMPARISON.CATEGORIES')}>
              {ACTION_CATEGORIES.map((cat) => (
                <Tab key={cat.id} id={cat.id}>
                  {t(cat.labelKey)}
                </Tab>
              ))}
            </TabList>
            {ACTION_CATEGORIES.map((cat) => {
              const catActions = new Set(cat.actions.map((a) => a.action));
              const inCategory = (path: string) => {
                const parsed = parsePermissionString(path);
                return !!parsed && catActions.has(parsed.action);
              };
              return (
                <TabPanel key={cat.id} id={cat.id}>
                  <div className="p-3">
                    <StructuredDiffGrid
                      versions={versions}
                      renderHeader={renderHeader}
                      renderValue={renderValue}
                      rowFilter={inCategory}
                      // A permission set has no history to walk; "since first"
                      // is the natural reading regardless of how many are picked.
                      defaultBaseline="first"
                      // ✓ / — already says granted or not; the cell colour says
                      // whether that differs from the baseline. Nothing else to add.
                      hideStatusMarks
                    />
                  </div>
                </TabPanel>
              );
            })}
          </Tabs>
        </Surface>
      )}
    </div>
  );
}
