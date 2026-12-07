/**
 * ServiceFunctionsPanel — one card per Lambda in a domain, each with its own
 * traffic/latency/concurrency charts, brushed to the same window as everything else
 * on the service page.
 *
 * This is the view the domain-aggregated timeline cannot give: the aggregate answers
 * "is this domain healthy", and this answers "which function is the problem". The
 * backend returns functions busiest-first, so the loud ones lead and the search box
 * exists for everything below the fold rather than for the common case.
 */

import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Input, Spinner, Surface } from '@/shared/components/ui/primitives';
import type { TimelineMarker } from '@/shared/components/charts';
import type { ServiceFunction } from '../types';
import { MetricPanel } from './MetricPanel';

export interface ServiceFunctionsPanelProps {
  functions: ServiceFunction[];
  isLoading: boolean;
  isError: boolean;
  /** Deploy/alarm annotations overlaid on every function's charts. */
  markers?: TimelineMarker[];
}

/**
 * How many function cards render before the operator asks for more.
 *
 * Each card draws three charts, and each chart is a measured SVG plot — so an
 * unbounded list is 3x the function count in simultaneous charts, which on a wide
 * domain is a slow first paint and a lot of retained layout for rows nobody has
 * scrolled to. The backend already returns functions busiest-first, so the first page
 * is the interesting one; the search box reaches anything below it by name.
 */
const INITIAL_VISIBLE = 6;

export function ServiceFunctionsPanel({
  functions,
  isLoading,
  isError,
  markers,
}: ServiceFunctionsPanelProps) {
  const { t } = useI18n('settings');
  const [search, setSearch] = useState('');
  const [visible, setVisible] = useState(INITIAL_VISIBLE);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return functions;
    return functions.filter((entry) => entry.function.toLowerCase().includes(needle));
  }, [functions, search]);

  // A narrowed search should show what it matched, not the first page of it.
  const shown = useMemo(() => filtered.slice(0, visible), [filtered, visible]);
  const hiddenCount = filtered.length - shown.length;

  if (isLoading) {
    return (
      <div className="flex justify-center py-10">
        <Spinner size="sm" />
      </div>
    );
  }

  if (isError) {
    return (
      <p className="py-10 text-center text-sm text-danger">
        {t('PLATFORM_OBSERVABILITY.SERVICE.FUNCTIONS_FAILED')}
      </p>
    );
  }

  if (functions.length === 0) {
    return (
      <p className="py-10 text-center text-sm text-text-secondary">
        {t('PLATFORM_OBSERVABILITY.SERVICE.NO_FUNCTIONS')}
      </p>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.SERVICE.FUNCTION_COUNT', { count: functions.length })}
        </p>
        <Input
          size="sm"
          aria-label={t('PLATFORM_OBSERVABILITY.SERVICE.FUNCTION_SEARCH')}
          placeholder={t('PLATFORM_OBSERVABILITY.SERVICE.FUNCTION_SEARCH')}
          value={search}
          onChange={setSearch}
        />
      </div>

      {filtered.length === 0 ? (
        <p className="py-6 text-center text-sm text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.SERVICE.NO_FUNCTION_MATCH')}
        </p>
      ) : (
        shown.map((entry) => (
          <Surface key={entry.function} variant="card">
            <Surface.Header>
              <h3 className="truncate font-mono text-sm text-text" title={entry.function}>
                {entry.function}
              </h3>
            </Surface.Header>
            <Surface.Body>
              <div className="grid gap-4 lg:grid-cols-3">
                <MetricPanel
                  title={t('PLATFORM_OBSERVABILITY.METRICS.TRAFFIC')}
                  series={entry.series}
                  metrics={['invocations', 'errors', 'throttles']}
                  markers={markers}
                />
                <MetricPanel
                  title={t('PLATFORM_OBSERVABILITY.METRICS.LATENCY')}
                  series={entry.series}
                  metrics={['durationP95']}
                  unit="milliseconds"
                  markers={markers}
                />
                <MetricPanel
                  title={t('PLATFORM_OBSERVABILITY.SERVICE.CONCURRENCY')}
                  series={entry.series}
                  metrics={['concurrency']}
                  markers={markers}
                />
              </div>
            </Surface.Body>
          </Surface>
        ))
      )}

      {hiddenCount > 0 && (
        <div className="flex justify-center">
          <Button
            size="sm"
            variant="outline"
            onPress={() => setVisible((current) => current + INITIAL_VISIBLE)}
          >
            {t('PLATFORM_OBSERVABILITY.SERVICE.SHOW_MORE_FUNCTIONS', { count: hiddenCount })}
          </Button>
        </div>
      )}
    </div>
  );
}
