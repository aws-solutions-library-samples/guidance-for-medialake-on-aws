/**
 * IntegrationFilterBar
 *
 * Type + status + search filtering over the integrations list.
 *
 * The page previously offered two tabs (All / Inference providers), so five of the
 * seven types and all eight lifecycle statuses the API returns were unreachable in
 * the UI — an expired or revoked credential could not be found without scrolling
 * the whole table.
 *
 * `storage_connector` is omitted from the type list on purpose: it is reserved for
 * future non-S3 connectors and has no producer or consumer, so offering it as a
 * filter would advertise a category that is always empty.
 */

import { useI18n } from '@/i18n';
import { Input, Select, SelectItem, Button } from '@/shared/components/ui/primitives';
import { X } from 'lucide-react';
import type { IntegrationStatus, IntegrationType } from '../types';

export interface IntegrationFilterValues {
  search: string;
  type: IntegrationType | 'all';
  status: IntegrationStatus | 'all';
}

export const EMPTY_FILTERS: IntegrationFilterValues = {
  search: '',
  type: 'all',
  status: 'all',
};

const TYPE_OPTIONS: (IntegrationType | 'all')[] = [
  'all',
  'inference_provider',
  'search_provider',
  'pipeline_node',
  'secure_value',
  'notification_channel',
  'custom',
];

const STATUS_OPTIONS: (IntegrationStatus | 'all')[] = [
  'all',
  'active',
  'pending',
  'inactive',
  'expired',
  'rotating',
  'failed',
  'revoked',
];

const TYPE_ITEMS = TYPE_OPTIONS.map((id) => ({ id }));
const STATUS_ITEMS = STATUS_OPTIONS.map((id) => ({ id }));

export function IntegrationFilterBar({
  value,
  onChange,
}: {
  value: IntegrationFilterValues;
  onChange: (next: IntegrationFilterValues) => void;
}) {
  const { t } = useI18n(['integrations', 'common']);

  const isFiltered = value.search !== '' || value.type !== 'all' || value.status !== 'all';

  return (
    <div className="flex flex-wrap items-end gap-3 px-4 py-3">
      <div className="min-w-[220px] flex-1">
        <Input
          label={t('FILTERS.SEARCH')}
          placeholder={t('FILTERS.SEARCH_PLACEHOLDER')}
          value={value.search}
          onChange={(search) => onChange({ ...value, search })}
        />
      </div>

      <Select
        label={t('COLUMNS.TYPE')}
        items={TYPE_ITEMS}
        selectedKey={value.type}
        onSelectionChange={(key) => onChange({ ...value, type: key as IntegrationType | 'all' })}
        className="min-w-[180px]"
      >
        {(item) => {
          const option = (item as { id: IntegrationType | 'all' }).id;
          const label =
            option === 'all' ? t('FILTERS.ALL_TYPES') : t(`TYPES.${option.toUpperCase()}`);
          return (
            <SelectItem id={option} textValue={label}>
              {label}
            </SelectItem>
          );
        }}
      </Select>

      <Select
        label={t('COLUMNS.STATUS')}
        items={STATUS_ITEMS}
        selectedKey={value.status}
        onSelectionChange={(key) =>
          onChange({ ...value, status: key as IntegrationStatus | 'all' })
        }
        className="min-w-[160px]"
      >
        {(item) => {
          const option = (item as { id: IntegrationStatus | 'all' }).id;
          const label =
            option === 'all' ? t('FILTERS.ALL_STATUSES') : t(`STATUS.${option.toUpperCase()}`);
          return (
            <SelectItem id={option} textValue={label}>
              {label}
            </SelectItem>
          );
        }}
      </Select>

      {isFiltered && (
        <Button variant="ghost" size="sm" onPress={() => onChange(EMPTY_FILTERS)}>
          <X className="mr-1 h-4 w-4" />
          {t('FILTERS.CLEAR')}
        </Button>
      )}
    </div>
  );
}

/**
 * Apply the filter values client-side.
 *
 * Type and status are also sent to the API, but search is local: the list endpoint
 * has no name query, and filtering the already-fetched page avoids a round-trip per
 * keystroke.
 */
export function matchesFilters(
  integration: { name: string; displayName?: string; provider?: string; tags?: string[] },
  value: IntegrationFilterValues
): boolean {
  const query = value.search.trim().toLowerCase();
  if (!query) return true;
  const haystack = [
    integration.name,
    integration.displayName,
    integration.provider,
    ...(integration.tags ?? []),
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
  return haystack.includes(query);
}
