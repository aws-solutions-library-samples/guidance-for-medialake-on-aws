/**
 * The column preset of a region: five choices, each drawn as a tiny schematic of the columns
 * it makes, so the author picks a layout by its shape rather than by its name.
 *
 * A region is a group's body, or the page-level grid of a groupless view. The picker shows
 * the EFFECTIVE preset (what the page will draw) and always writes an explicit value, because
 * choosing `two` in a rail view is a real decision (absent means one column there). Changing
 * it never moves a section: placements stay as authored and the page decides where one a
 * preset cannot honour draws, with the server's advisory finding (ENTITYVIEW-048) saying so.
 */

import { useId } from 'react';
import { useI18n } from '@/i18n';
import { ToggleButton } from '@/shared/components/ui/primitives';
import { COLUMN_PRESETS, type ViewColumns } from '@/features/entities/view-renderer';
import { Hint } from './InspectorControls';

/** Relative column widths per preset: the schematic IS the layout's proportions. */
const SCHEMATIC: Record<ViewColumns, readonly number[]> = {
  one: [1],
  two: [1, 1],
  three: [1, 1, 1],
  'wide-left': [2, 1],
  'wide-right': [1, 2],
};

const LABEL_KEY: Record<ViewColumns, string> = {
  one: 'VIEW_BUILDER.INSPECTOR.COLUMNS_ONE',
  two: 'VIEW_BUILDER.INSPECTOR.COLUMNS_TWO',
  three: 'VIEW_BUILDER.INSPECTOR.COLUMNS_THREE',
  'wide-left': 'VIEW_BUILDER.INSPECTOR.COLUMNS_WIDE_LEFT',
  'wide-right': 'VIEW_BUILDER.INSPECTOR.COLUMNS_WIDE_RIGHT',
};

export function Schematic({ columns }: { columns: ViewColumns }) {
  return (
    <span className="flex h-4 w-9 gap-0.5" aria-hidden="true" data-schematic={columns}>
      {SCHEMATIC[columns].map((weight, index) => (
        <span
          key={index}
          className="rounded-sm bg-current opacity-60"
          style={{ flex: `${weight} 1 0%` }}
        />
      ))}
    </span>
  );
}

export function ColumnsPicker({
  value,
  onChange,
  testId,
}: {
  value: ViewColumns;
  onChange: (columns: ViewColumns) => void;
  testId: string;
}) {
  const { t } = useI18n('entities');
  const labelId = useId();
  return (
    <div className="space-y-1.5" data-testid={testId}>
      <p className="text-[10px] text-text-secondary" id={labelId}>
        {t('VIEW_BUILDER.INSPECTOR.COLUMNS_FIELD')}
      </p>
      <div className="flex flex-wrap gap-1" role="group" aria-labelledby={labelId}>
        {COLUMN_PRESETS.map((preset) => (
          <ToggleButton
            key={preset}
            size="sm"
            isSelected={value === preset}
            onChange={() => onChange(preset)}
            aria-label={t(LABEL_KEY[preset])}
            data-testid={`${testId}-${preset}`}
          >
            <span className="flex flex-col items-center gap-1">
              <Schematic columns={preset} />
              <span className="text-micro-1">{t(LABEL_KEY[preset])}</span>
            </span>
          </ToggleButton>
        ))}
      </div>
      <Hint testId={`${testId}-note`}>{t('VIEW_BUILDER.INSPECTOR.COLUMNS_HINT')}</Hint>
    </div>
  );
}
