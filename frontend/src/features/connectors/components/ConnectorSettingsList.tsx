/**
 * ConnectorSettingsList — a connector's settings as label / value rows.
 *
 * One renderer for every surface that shows settings (the wizard's review, the detail
 * page's settings table, the cards' identity), labelled by the type's declaration and
 * valued from `config`, so no surface knows a connector type. Groups nest their rows,
 * lists read as one chip per entry, and a setting with no value says so.
 */

import { clsx } from 'clsx';
import { Chip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useIntegration } from '@/features/integrations/api';
import { useApiFieldOptions } from '@/features/workflow-canvas/components/fields/useApiFieldOptions';
import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import { settingRows, type SettingRow, type SettingRowsOptions } from '../model/settings';
import type { ConnectorSettings } from '../types';

export interface ConnectorSettingsListProps {
  parameters: readonly NodeFieldDescriptor[];
  config: ConnectorSettings | null | undefined;
  /** `table`: the detail page and the review. `compact`: a card's few identity rows. */
  variant?: 'table' | 'compact';
  /** See {@link SettingRowsOptions.skipEmpty}. */
  skipEmpty?: SettingRowsOptions['skipEmpty'];
  /**
   * Read a chosen option's label and an integration's name instead of the stored id.
   * Each costs a request (served from cache when the form just listed them), so it is
   * for a single connector — the review — not for a list of cards.
   */
  resolveLabels?: boolean;
  className?: string;
  'data-testid'?: string;
}

/** The label the options source gives a stored value ("Main camera"), or the value. */
function ApiOptionLabel({
  source,
  value,
  siblings,
}: {
  source: string;
  value: string;
  siblings: ConnectorSettings;
}) {
  const { data } = useApiFieldOptions(source, siblings);
  const label = data?.find((option) => option.value === value)?.label;
  return <>{label && label !== value ? `${label} (${value})` : value}</>;
}

/** An integration's display name, or its id while it is unknown. */
function IntegrationName({ id }: { id: string }) {
  const { data } = useIntegration(id);
  return <>{data?.displayName || data?.name || id}</>;
}

function RowValue({
  row,
  siblings,
  resolveLabels,
  notSet,
}: {
  row: SettingRow;
  siblings: ConnectorSettings;
  resolveLabels: boolean;
  notSet: string;
}) {
  const { value, field, raw } = row;
  if (value.kind === 'empty') return <span className="text-text-secondary">{notSet}</span>;
  if (value.kind === 'list') {
    return (
      <span className="inline-flex flex-wrap justify-end gap-1">
        {value.items.map((item, index) => (
          <Chip key={`${item}-${index}`} size="sm" className="font-mono text-xs">
            {item}
          </Chip>
        ))}
      </span>
    );
  }
  if (value.kind === 'group') return null;
  const source = (field as { optionsSource?: string }).optionsSource;
  if (resolveLabels && typeof raw === 'string') {
    if (field.type === 'select' && source?.startsWith('api:')) {
      return <ApiOptionLabel source={source} value={raw} siblings={siblings} />;
    }
    if (field.type === 'integration_reference') return <IntegrationName id={raw} />;
  }
  return <>{value.text}</>;
}

function Rows({
  rows,
  siblings,
  variant,
  resolveLabels,
  notSet,
  depth,
}: {
  rows: SettingRow[];
  siblings: ConnectorSettings;
  variant: 'table' | 'compact';
  resolveLabels: boolean;
  notSet: string;
  depth: number;
}) {
  return (
    <>
      {rows.map((row) => (
        <div key={row.path} data-setting={row.path}>
          <div
            className={clsx(
              'flex items-start justify-between gap-4',
              variant === 'table' ? 'py-2 border-b border-border/30 last:border-0' : 'gap-3 text-sm'
            )}
          >
            <span
              className={clsx(
                'shrink-0 text-text-secondary',
                variant === 'table' ? 'text-xs' : 'text-sm'
              )}
            >
              {row.label}
            </span>
            <span
              className={clsx(
                'min-w-0 text-right text-text break-all',
                variant === 'table' ? 'text-sm' : 'truncate text-xs font-medium'
              )}
              title={row.value.kind === 'text' ? row.value.text : undefined}
            >
              <RowValue
                row={row}
                siblings={siblings}
                resolveLabels={resolveLabels}
                notSet={notSet}
              />
            </span>
          </div>
          {row.value.kind === 'group' && (
            <div className={clsx('border-l border-border/40', depth > 0 ? 'pl-3' : 'ml-1 pl-3')}>
              <Rows
                rows={row.value.rows}
                siblings={(row.raw ?? {}) as ConnectorSettings}
                variant={variant}
                resolveLabels={resolveLabels}
                notSet={notSet}
                depth={depth + 1}
              />
            </div>
          )}
        </div>
      ))}
    </>
  );
}

export function ConnectorSettingsList({
  parameters,
  config,
  variant = 'table',
  skipEmpty = 'none',
  resolveLabels = false,
  className,
  'data-testid': testId,
}: ConnectorSettingsListProps) {
  const { t } = useI18n(['settings', 'common']);
  const rows = settingRows(parameters, config, { t, skipEmpty });
  if (rows.length === 0) return null;
  return (
    <div
      className={clsx(variant === 'compact' ? 'space-y-2.5' : 'space-y-0', className)}
      data-testid={testId}
    >
      <Rows
        rows={rows}
        siblings={config ?? {}}
        variant={variant}
        resolveLabels={resolveLabels}
        notSet={t('CONNECTORS.SETTINGS.NOT_SET')}
        depth={0}
      />
    </div>
  );
}

export default ConnectorSettingsList;
