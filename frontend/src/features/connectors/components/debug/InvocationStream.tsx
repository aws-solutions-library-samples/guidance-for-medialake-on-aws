/**
 * InvocationStream — recent Worker invocations.
 *
 * Failure-first, filterable (window / outcome / origin / object-key search) table sourced from
 * the Worker's structured invocation logs via CloudWatch Logs Insights. Empty when the Worker
 * has produced no recent invocations.
 */

import { useState } from 'react';
import { Input, Select, SelectItem, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useInvocations } from '../../api';
import { invocationVocabulary } from '../../model/invocationFilters';
import type { Capability, InvocationFilters } from '../../types';
import { OutcomePill } from './OutcomePill';

export interface InvocationStreamProps {
  connectorId: string;
  /** What the connector's worker does: decides which outcomes and origins it can report. */
  capabilities?: readonly Capability[];
}

interface Option {
  id: string;
  label: string;
}

const WINDOWS = ['1h', '6h', '24h', '7d'] as const;

export function InvocationStream({ connectorId, capabilities }: InvocationStreamProps) {
  const { t } = useI18n(['settings']);
  const [filters, setFilters] = useState<InvocationFilters>({ window: '24h', limit: 200 });
  const { data, isLoading } = useInvocations(connectorId, filters);

  const update = (patch: Partial<InvocationFilters>) =>
    setFilters((prev) => ({ ...prev, ...patch }));

  const windowOptions: Option[] = WINDOWS.map((w) => ({ id: w, label: w }));
  const vocabulary = invocationVocabulary(capabilities);
  const outcomeOptions: Option[] = [
    { id: 'all', label: t('CONNECTORS.DEBUG.INVOCATIONS.ALL_OUTCOMES') },
    ...vocabulary.outcomes.map((o) => ({
      id: o,
      label: t(`CONNECTORS.DEBUG.OUTCOME.${o.toUpperCase()}`, { defaultValue: o }),
    })),
  ];
  const originOptions: Option[] = [
    { id: 'all', label: t('CONNECTORS.DEBUG.INVOCATIONS.ALL_ORIGINS') },
    ...vocabulary.origins.map((o) => ({
      id: o,
      label: t(`CONNECTORS.DEBUG.ORIGIN.${o.toUpperCase()}`, { defaultValue: o }),
    })),
  ];
  // A live-source worker keys its lines by source or derived asset id, not object key.
  const searchLabel = capabilities?.includes('sources')
    ? t('CONNECTORS.DEBUG.INVOCATIONS.SEARCH_SOURCE')
    : t('CONNECTORS.DEBUG.INVOCATIONS.SEARCH');

  return (
    <Surface variant="card" className="p-4 space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <Select
          aria-label={t('CONNECTORS.DEBUG.INVOCATIONS.WINDOW')}
          items={windowOptions}
          selectedKey={filters.window}
          onSelectionChange={(key) => update({ window: key as InvocationFilters['window'] })}
          className="w-28"
        >
          {(item: Option) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select
          aria-label={t('CONNECTORS.DEBUG.INVOCATIONS.OUTCOME')}
          items={outcomeOptions}
          selectedKey={filters.outcome ?? 'all'}
          onSelectionChange={(key) =>
            update({ outcome: key === 'all' ? undefined : (key as string) })
          }
          className="w-36"
        >
          {(item: Option) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select
          aria-label={t('CONNECTORS.DEBUG.INVOCATIONS.ORIGIN')}
          items={originOptions}
          selectedKey={filters.origin ?? 'all'}
          onSelectionChange={(key) =>
            update({ origin: key === 'all' ? undefined : (key as string) })
          }
          className="w-36"
        >
          {(item: Option) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Input
          aria-label={searchLabel}
          placeholder={searchLabel}
          value={filters.q ?? ''}
          onChange={(value) => update({ q: value || undefined })}
          className="w-56"
        />
      </div>

      {isLoading ? (
        <div className="flex justify-center p-6">
          <Spinner size="sm" />
        </div>
      ) : !data || data.invocations.length === 0 ? (
        <p className="p-4 text-center text-sm text-text-secondary">
          {t('CONNECTORS.DEBUG.INVOCATIONS.EMPTY')}
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-left text-xs text-text-secondary">
                <th className="py-2 pr-3">{t('CONNECTORS.DEBUG.INVOCATIONS.TIME')}</th>
                <th className="py-2 pr-3">{t('CONNECTORS.DEBUG.INVOCATIONS.OBJECT')}</th>
                <th className="py-2 pr-3">{t('CONNECTORS.DEBUG.INVOCATIONS.ORIGIN')}</th>
                <th className="py-2 pr-3">{t('CONNECTORS.DEBUG.INVOCATIONS.OUTCOME')}</th>
                <th className="py-2 pr-3">{t('CONNECTORS.DEBUG.INVOCATIONS.ERROR')}</th>
                <th className="py-2 text-right">{t('CONNECTORS.DEBUG.INVOCATIONS.DURATION')}</th>
              </tr>
            </thead>
            <tbody>
              {data.invocations.map((inv, i) => (
                <tr
                  key={`${inv.objectKey}-${inv.timestamp}-${i}`}
                  className="border-b border-border/50"
                >
                  <td className="py-2 pr-3 whitespace-nowrap text-text-secondary">
                    {inv.timestamp}
                  </td>
                  <td className="py-2 pr-3 font-mono text-xs text-text" title={inv.objectKey}>
                    <span className="block max-w-[22rem] truncate">{inv.objectKey}</span>
                  </td>
                  <td className="py-2 pr-3 text-text-secondary">
                    {t(`CONNECTORS.DEBUG.ORIGIN.${inv.origin.toUpperCase()}`, {
                      defaultValue: inv.origin,
                    })}
                  </td>
                  <td className="py-2 pr-3">
                    <OutcomePill outcome={inv.outcome} />
                  </td>
                  <td className="py-2 pr-3 font-mono text-xs text-status-error-text">
                    {inv.errorCode ?? ''}
                  </td>
                  <td className="py-2 text-right text-text-secondary">
                    {inv.durationMs != null ? `${inv.durationMs} ms` : ''}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Surface>
  );
}
