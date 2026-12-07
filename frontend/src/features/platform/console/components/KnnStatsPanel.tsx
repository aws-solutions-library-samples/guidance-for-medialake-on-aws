/**
 * KnnStatsPanel — a visualized view of the OpenSearch k-NN (vector) plugin, on the
 * OpenSearch console page.
 *
 * The three k-NN presets (`knn_stats`, `knn_indexes`, `knn_index_stats`) are already
 * runnable from {@link PresetToolsPanel}, but they hand back raw OpenSearch JSON —
 * fine for an ad-hoc probe, poor for the recurring question "is the vector cache
 * healthy and how big is each index". This panel runs the two cluster-scoped presets
 * and renders the numbers an operator actually reads: graph native-memory usage, the
 * cache hit ratio (the single best signal of KNN query health), and a table of the
 * `vec-osm-*` indexes with their document counts and store sizes.
 *
 * Defensive by construction: the payloads are upstream OpenSearch shapes that vary by
 * version, so every field is read through optional access and rendered as "—" when
 * absent rather than throwing. Nothing here is on the render path until the operator
 * presses Load, matching the console's deliberate no-auto-query posture.
 */

import { useCallback, useMemo, useState } from 'react';
import { Database, Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { formatBytes } from '@/shared/utils/fieldValue';
import { formatNumber } from '@/shared/utils/format';
import { useRunPresetTool } from '../api';
import type { ConsoleResult } from '../types';

/** Read `obj.path.to.value` without throwing on any missing link. */
function dig(source: unknown, path: string[]): unknown {
  let current = source;
  for (const key of path) {
    if (current == null || typeof current !== 'object') return undefined;
    current = (current as Record<string, unknown>)[key];
  }
  return current;
}

function asNumber(value: unknown): number | undefined {
  const n = typeof value === 'string' ? Number(value) : value;
  return typeof n === 'number' && Number.isFinite(n) ? n : undefined;
}

/** Unwrap a preset result to its OpenSearch payload (`result` or `response`). */
function payloadOf(result: ConsoleResult | undefined): unknown {
  if (!result || result.ok === false) return undefined;
  if (result.result !== undefined) return result.result;
  return result.response;
}

interface KnnClusterStats {
  cacheUsedBytes?: number;
  hits?: number;
  misses?: number;
  evictions?: number;
  graphQueryRequests?: number;
  circuitBreakerTripped?: boolean;
}

/**
 * Sum the node-level `_plugins/_knn/stats` counters into a cluster view.
 *
 * k-NN reports per node under `nodes.{id}.*`; an operator wants the cluster total,
 * so the counters are summed and the circuit breaker is OR-ed (tripped anywhere is
 * tripped). Field names follow the k-NN plugin's snake_case stat ids.
 */
function readKnnStats(payload: unknown): KnnClusterStats {
  const nodes = dig(payload, ['nodes']);
  const stats: KnnClusterStats = {
    cacheUsedBytes: 0,
    hits: 0,
    misses: 0,
    evictions: 0,
    graphQueryRequests: 0,
    circuitBreakerTripped: false,
  };
  if (nodes == null || typeof nodes !== 'object') return stats;

  for (const node of Object.values(nodes as Record<string, unknown>)) {
    stats.cacheUsedBytes! += asNumber(dig(node, ['graph_memory_usage'])) ?? 0;
    stats.hits! += asNumber(dig(node, ['hit_count'])) ?? 0;
    stats.misses! += asNumber(dig(node, ['miss_count'])) ?? 0;
    stats.evictions! += asNumber(dig(node, ['eviction_count'])) ?? 0;
    stats.graphQueryRequests! += asNumber(dig(node, ['graph_query_requests'])) ?? 0;
    if (dig(node, ['cache_capacity_reached']) === true) stats.circuitBreakerTripped = true;
  }
  return stats;
}

interface VectorIndexRow {
  index: string;
  health?: string;
  docsCount?: number;
  storeSizeBytes?: number;
}

function readIndexes(payload: unknown): VectorIndexRow[] {
  const indices = dig(payload, ['indices']);
  if (!Array.isArray(indices)) return [];
  return indices.map((row) => ({
    index: String(dig(row, ['index']) ?? ''),
    health: dig(row, ['health']) as string | undefined,
    docsCount: asNumber(dig(row, ['docs.count'])),
    storeSizeBytes: asNumber(dig(row, ['store.size'])),
  }));
}

export function KnnStatsPanel() {
  const { t } = useI18n('settings');
  const runStats = useRunPresetTool('opensearch');
  const runIndexes = useRunPresetTool('opensearch');
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(() => {
    setLoaded(true);
    runStats.mutate({ toolId: 'knn_stats' });
    runIndexes.mutate({ toolId: 'knn_indexes' });
  }, [runStats, runIndexes]);

  const stats = useMemo(() => readKnnStats(payloadOf(runStats.data)), [runStats.data]);
  const indexes = useMemo(() => readIndexes(payloadOf(runIndexes.data)), [runIndexes.data]);

  const hitRatio = useMemo(() => {
    const total = (stats.hits ?? 0) + (stats.misses ?? 0);
    return total > 0 ? (stats.hits ?? 0) / total : undefined;
  }, [stats]);

  const isLoading = runStats.isPending || runIndexes.isPending;

  return (
    <Surface variant="panel">
      <Surface.Header>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Database aria-hidden="true" className="h-4 w-4 text-primary" />
            <h3 className="text-lg font-semibold text-text">{t('SERVICE_CONSOLE.KNN.TITLE')}</h3>
          </div>
          <Button variant="primary" size="sm" onPress={load} isDisabled={isLoading}>
            <Play className="mr-1 h-3.5 w-3.5" />
            {isLoading
              ? t('SERVICE_CONSOLE.KNN.LOADING')
              : loaded
                ? t('SERVICE_CONSOLE.KNN.RELOAD')
                : t('SERVICE_CONSOLE.KNN.LOAD')}
          </Button>
        </div>
        <p className="mt-1 text-sm text-text-secondary">{t('SERVICE_CONSOLE.KNN.DESC')}</p>
      </Surface.Header>
      <Surface.Body>
        {!loaded ? (
          <p className="py-6 text-center text-sm text-text-secondary">
            {t('SERVICE_CONSOLE.KNN.IDLE')}
          </p>
        ) : isLoading ? (
          <div className="flex justify-center py-8">
            <Spinner size="sm" />
          </div>
        ) : (
          <div className="space-y-5">
            {runStats.isError ? (
              <p className="text-sm text-danger">{t('SERVICE_CONSOLE.KNN.STATS_FAILED')}</p>
            ) : (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
                <StatCard
                  label={t('SERVICE_CONSOLE.KNN.CACHE_USED')}
                  value={
                    stats.cacheUsedBytes != null ? formatBytes(stats.cacheUsedBytes) : undefined
                  }
                />
                <StatCard
                  label={t('SERVICE_CONSOLE.KNN.HIT_RATIO')}
                  value={hitRatio != null ? `${(hitRatio * 100).toFixed(1)}%` : undefined}
                  emphasis={hitRatio != null && hitRatio < 0.8 ? 'warning' : undefined}
                />
                <StatCard
                  label={t('SERVICE_CONSOLE.KNN.EVICTIONS')}
                  value={stats.evictions != null ? formatNumber(stats.evictions) : undefined}
                />
                <StatCard
                  label={t('SERVICE_CONSOLE.KNN.GRAPH_QUERIES')}
                  value={
                    stats.graphQueryRequests != null
                      ? formatNumber(stats.graphQueryRequests)
                      : undefined
                  }
                />
                <StatCard
                  label={t('SERVICE_CONSOLE.KNN.CIRCUIT_BREAKER')}
                  value={
                    stats.circuitBreakerTripped
                      ? t('SERVICE_CONSOLE.KNN.CB_TRIPPED')
                      : t('SERVICE_CONSOLE.KNN.CB_OK')
                  }
                  emphasis={stats.circuitBreakerTripped ? 'danger' : undefined}
                />
              </div>
            )}

            <div>
              <h4 className="mb-2 text-sm font-medium text-text">
                {t('SERVICE_CONSOLE.KNN.INDEXES_TITLE')}
              </h4>
              {runIndexes.isError ? (
                <p className="text-sm text-danger">{t('SERVICE_CONSOLE.KNN.INDEXES_FAILED')}</p>
              ) : indexes.length === 0 ? (
                <p className="text-sm text-text-secondary">{t('SERVICE_CONSOLE.KNN.NO_INDEXES')}</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <caption className="sr-only">
                      {t('SERVICE_CONSOLE.KNN.INDEXES_CAPTION')}
                    </caption>
                    <thead>
                      <tr className="text-xs text-text-secondary">
                        <th scope="col" className="py-2 pr-3 text-left font-medium">
                          {t('SERVICE_CONSOLE.KNN.COL_INDEX')}
                        </th>
                        <th scope="col" className="py-2 pr-3 text-left font-medium">
                          {t('SERVICE_CONSOLE.KNN.COL_HEALTH')}
                        </th>
                        <th scope="col" className="py-2 pr-3 text-right font-medium">
                          {t('SERVICE_CONSOLE.KNN.COL_DOCS')}
                        </th>
                        <th scope="col" className="py-2 text-right font-medium">
                          {t('SERVICE_CONSOLE.KNN.COL_SIZE')}
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {indexes.map((row) => (
                        <tr key={row.index} className="border-t border-surface-border">
                          <th
                            scope="row"
                            className="max-w-[24rem] truncate py-2 pr-3 text-left font-normal font-mono text-text"
                            title={row.index}
                          >
                            {row.index}
                          </th>
                          <td className="py-2 pr-3 text-text-secondary">{row.health ?? '—'}</td>
                          <td className="py-2 pr-3 text-right tabular-nums text-text">
                            {row.docsCount != null ? formatNumber(row.docsCount) : '—'}
                          </td>
                          <td className="py-2 text-right tabular-nums text-text-secondary">
                            {row.storeSizeBytes != null ? formatBytes(row.storeSizeBytes) : '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        )}
      </Surface.Body>
    </Surface>
  );
}

function StatCard({
  label,
  value,
  emphasis,
}: {
  label: string;
  value?: string;
  emphasis?: 'warning' | 'danger';
}) {
  const color =
    emphasis === 'danger'
      ? 'text-status-error-text'
      : emphasis === 'warning'
        ? 'text-status-warning-text'
        : 'text-text';
  return (
    <div className="rounded-lg border border-surface-border bg-surface-variant p-3">
      <p className="text-xs text-text-secondary">{label}</p>
      <p className={`mt-1 text-lg font-semibold tabular-nums ${color}`}>{value ?? '—'}</p>
    </div>
  );
}
