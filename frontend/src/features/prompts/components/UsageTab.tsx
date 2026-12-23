/**
 * Usage tab — rollups for a prompt, plus the individual invocations.
 *
 * The rollups answer "how much" (executions, tokens, latency over a period). The
 * log below answers "which version, called by what, and what did it send" — the
 * questions an average cannot.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Select, SelectItem, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useUsage } from '../api';
import { ExecutionLog } from './ExecutionLog';
import type { UsagePeriod } from '../types';

interface UsageTabProps {
  promptId: string;
}

interface StatCardProps {
  label: string;
  value: string | number;
  accent?: 'success' | 'error' | 'default';
}

function StatCard({ label, value, accent = 'default' }: StatCardProps) {
  const accentClass =
    accent === 'success'
      ? 'text-status-success-text'
      : accent === 'error'
        ? 'text-status-error-text'
        : 'text-text';
  return (
    <Surface variant="card" className="p-4">
      <p className="text-xs text-text-secondary">{label}</p>
      <p className={`text-2xl font-bold mt-1 ${accentClass}`}>{value}</p>
    </Surface>
  );
}

export function UsageTab({ promptId }: UsageTabProps) {
  const { t, currentLanguage } = useI18n(['prompts', 'common']);
  const [period, setPeriod] = useState<UsagePeriod>('7d');
  const { data: usage, isLoading } = useUsage(promptId, period);

  const periodOptions = [
    { id: '1d', label: t('USAGE.PERIOD_1D') },
    { id: '7d', label: t('USAGE.PERIOD_7D') },
    { id: '30d', label: t('USAGE.PERIOD_30D') },
    { id: '90d', label: t('USAGE.PERIOD_90D') },
    { id: '365d', label: t('USAGE.PERIOD_365D') },
  ];

  const numberFormat = new Intl.NumberFormat(currentLanguage);
  const summary = usage?.summary;
  const hasUsage = (summary?.totalExecutions ?? 0) > 0;

  return (
    <div className="space-y-6 pt-4">
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <h3 className="text-sm font-medium text-text">{t('USAGE.TITLE')}</h3>
        <Select
          label={t('USAGE.PERIOD')}
          items={periodOptions}
          selectedKey={period}
          onSelectionChange={(key) => setPeriod(key as UsagePeriod)}
          className="min-w-[180px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-12">
          <Spinner size="lg" />
        </div>
      ) : !hasUsage ? (
        <div className="text-center py-12">
          <p className="text-sm text-text-secondary">{t('USAGE.EMPTY')}</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
          <StatCard
            label={t('USAGE.TOTAL_EXECUTIONS')}
            value={numberFormat.format(summary?.totalExecutions ?? 0)}
          />
          <StatCard
            label={t('USAGE.SUCCESSFUL')}
            value={numberFormat.format(summary?.successfulExecutions ?? 0)}
            accent="success"
          />
          <StatCard
            label={t('USAGE.FAILED')}
            value={numberFormat.format(summary?.failedExecutions ?? 0)}
            accent={summary && summary.failedExecutions > 0 ? 'error' : 'default'}
          />
          <StatCard
            label={t('USAGE.AVG_LATENCY')}
            value={t('USAGE.MS', { value: numberFormat.format(summary?.avgLatencyMs ?? 0) })}
          />
          <StatCard
            label={t('USAGE.TOTAL_TOKENS')}
            value={numberFormat.format(summary?.totalTokens ?? 0)}
          />
          <StatCard
            label={t('USAGE.PROMPT_TOKENS')}
            value={numberFormat.format(summary?.promptTokens ?? 0)}
          />
          <StatCard
            label={t('USAGE.COMPLETION_TOKENS')}
            value={numberFormat.format(summary?.completionTokens ?? 0)}
          />
        </div>
      )}

      {/* The rollups above average the individual calls away; the log keeps them.
          Rendered unconditionally — it has its own empty state, and a prompt with
          no usage in the selected PERIOD may still have executions outside it. */}
      <ExecutionLog promptRef={promptId} />
    </div>
  );
}
