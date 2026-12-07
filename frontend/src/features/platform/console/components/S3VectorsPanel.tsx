/**
 * S3VectorsPanel — see and query the deployment's S3 Vector indexes.
 *
 * The vector plane's second half. OpenSearch's `vec-osm-*` indexes had a console and
 * a k-NN stats view; the `vec-s3-*` indexes had neither, so the only way to look at
 * them was the AWS console. This panel gives them an index list, the geometry that
 * index was created with, and a bounded nearest-neighbour query.
 *
 * **No free-form shell, deliberately.** Its siblings forward arbitrary commands and
 * therefore need a mutation guard; every operation here is a closed read (list,
 * describe, query), so there is nothing to guard and no write path to disable. The
 * bucket is never shown as an input because it is not one — the server reads it from
 * the deployment's SSM configuration.
 *
 * **Query by key, not by vector.** S3 Vectors' query API takes a vector, but no
 * operator types 512 floats into a form. The useful question is "what is near this
 * thing I already have", so the primary input is an existing vector's key, which the
 * server resolves to its vector before searching. A raw vector is accepted for the
 * rare case one is to hand.
 */

import { useCallback, useMemo, useState } from 'react';
import { Boxes, Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Input, Spinner, Surface } from '@/shared/components/ui/primitives';
import { formatNumber } from '@/shared/utils/format';
import { useRunS3VectorsQuery, useS3VectorIndexDetail, useS3VectorIndexes } from '../api';
import type { ConsoleResult, S3VectorHit, S3VectorsQueryResult } from '../types';
import { ResultViewer } from './ResultViewer';

/** Pull the typed query payload out of the console envelope, if it is there. */
function queryResultOf(result: ConsoleResult | undefined): S3VectorsQueryResult | undefined {
  if (!result || result.ok === false) return undefined;
  const payload = result.result;
  if (payload == null || typeof payload !== 'object') return undefined;
  const candidate = payload as S3VectorsQueryResult;
  return Array.isArray(candidate.vectors) ? candidate : undefined;
}

export function S3VectorsPanel() {
  const { t } = useI18n('settings');
  const indexes = useS3VectorIndexes();
  const [selected, setSelected] = useState<string | null>(null);
  const detail = useS3VectorIndexDetail(selected);

  const [key, setKey] = useState('');
  const [topK, setTopK] = useState('10');
  const runQuery = useRunS3VectorsQuery();

  const rows = useMemo(() => indexes.data?.indexes ?? [], [indexes.data]);
  const hits = queryResultOf(runQuery.data);

  const handleQuery = useCallback(() => {
    if (!selected || !key.trim()) return;
    const parsed = Number(topK);
    runQuery.mutate({
      index: selected,
      key: key.trim(),
      topK: Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : 10,
    });
  }, [selected, key, topK, runQuery]);

  return (
    <div className="space-y-4">
      <Surface variant="panel">
        <Surface.Header>
          <div className="flex items-center gap-2">
            <Boxes aria-hidden="true" className="h-4 w-4 text-primary" />
            <h3 className="text-lg font-semibold text-text">{t('SERVICE_CONSOLE.S3V.TITLE')}</h3>
          </div>
          <p className="mt-1 text-sm text-text-secondary">{t('SERVICE_CONSOLE.S3V.DESC')}</p>
          {indexes.data?.bucket && (
            <p className="mt-1 text-xs text-text-secondary">
              {t('SERVICE_CONSOLE.S3V.BUCKET')}:{' '}
              <span className="font-mono">{indexes.data.bucket}</span>
            </p>
          )}
        </Surface.Header>
        <Surface.Body>
          {indexes.isLoading ? (
            <div className="flex justify-center py-8">
              <Spinner size="sm" />
            </div>
          ) : indexes.isError ? (
            <p className="py-6 text-center text-sm text-danger">
              {t('SERVICE_CONSOLE.S3V.INDEXES_FAILED')}
            </p>
          ) : rows.length === 0 ? (
            <p className="py-6 text-center text-sm text-text-secondary">
              {t('SERVICE_CONSOLE.S3V.NO_INDEXES')}
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <caption className="sr-only">{t('SERVICE_CONSOLE.S3V.TABLE_CAPTION')}</caption>
                <thead>
                  <tr className="text-xs text-text-secondary">
                    <th scope="col" className="py-2 pr-3 text-left font-medium">
                      {t('SERVICE_CONSOLE.S3V.COL_INDEX')}
                    </th>
                    <th scope="col" className="py-2 pr-3 text-left font-medium">
                      {t('SERVICE_CONSOLE.S3V.COL_CREATED')}
                    </th>
                    <th scope="col" className="py-2 text-right font-medium">
                      {t('SERVICE_CONSOLE.S3V.COL_ACTION')}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.indexName} className="border-t border-surface-border">
                      <th
                        scope="row"
                        className="max-w-[22rem] truncate py-2 pr-3 text-left font-normal font-mono text-text"
                        title={row.indexName}
                      >
                        {row.indexName}
                        {selected === row.indexName && (
                          <Badge variant="default" className="ml-2">
                            {t('SERVICE_CONSOLE.S3V.SELECTED')}
                          </Badge>
                        )}
                      </th>
                      <td className="py-2 pr-3 text-text-secondary">
                        {row.creationTime ? new Date(row.creationTime).toLocaleString() : '—'}
                      </td>
                      <td className="py-2 text-right">
                        <Button
                          size="sm"
                          variant={selected === row.indexName ? 'primary' : 'outline'}
                          onPress={() => setSelected(row.indexName)}
                        >
                          {t('SERVICE_CONSOLE.S3V.SELECT')}
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Surface.Body>
      </Surface>

      {selected && (
        <Surface variant="card">
          <Surface.Header>
            <h4 className="font-mono text-sm text-text">{selected}</h4>
          </Surface.Header>
          <Surface.Body>
            {detail.isLoading ? (
              <Spinner size="sm" />
            ) : detail.isError ? (
              <p className="text-sm text-danger">{t('SERVICE_CONSOLE.S3V.DETAIL_FAILED')}</p>
            ) : (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <Stat
                  label={t('SERVICE_CONSOLE.S3V.DIMENSION')}
                  value={
                    detail.data?.index.dimension != null
                      ? formatNumber(detail.data.index.dimension)
                      : undefined
                  }
                />
                <Stat
                  label={t('SERVICE_CONSOLE.S3V.DISTANCE_METRIC')}
                  value={detail.data?.index.distanceMetric}
                />
                <Stat
                  label={t('SERVICE_CONSOLE.S3V.DATA_TYPE')}
                  value={detail.data?.index.dataType}
                />
                <Stat
                  label={t('SERVICE_CONSOLE.S3V.NON_FILTERABLE')}
                  value={
                    detail.data?.index.metadataConfiguration?.nonFilterableMetadataKeys?.length !=
                    null
                      ? String(
                          detail.data.index.metadataConfiguration.nonFilterableMetadataKeys.length
                        )
                      : undefined
                  }
                />
              </div>
            )}

            {/* Query by key: the mode that is actually usable from a console. */}
            <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-end">
              <div className="flex-1">
                <Input
                  label={t('SERVICE_CONSOLE.S3V.QUERY_KEY')}
                  value={key}
                  onChange={setKey}
                  placeholder={t('SERVICE_CONSOLE.S3V.QUERY_KEY_PLACEHOLDER')}
                  aria-label={t('SERVICE_CONSOLE.S3V.QUERY_KEY')}
                />
              </div>
              <div className="w-24 shrink-0">
                <Input
                  label={t('SERVICE_CONSOLE.S3V.TOP_K')}
                  value={topK}
                  onChange={setTopK}
                  aria-label={t('SERVICE_CONSOLE.S3V.TOP_K')}
                />
              </div>
              <Button
                variant="primary"
                size="sm"
                onPress={handleQuery}
                isDisabled={runQuery.isPending || !key.trim()}
              >
                <Play className="mr-1 h-3.5 w-3.5" />
                {runQuery.isPending
                  ? t('SERVICE_CONSOLE.S3V.QUERYING')
                  : t('SERVICE_CONSOLE.S3V.QUERY')}
              </Button>
            </div>
            <p className="mt-1 text-xs text-text-secondary">
              {t('SERVICE_CONSOLE.S3V.QUERY_HINT')}
            </p>
          </Surface.Body>
        </Surface>
      )}

      {/* Neighbours as a table when the shape is recognised, falling back to the raw
          envelope otherwise — an upstream error or an unexpected payload is still
          worth showing verbatim rather than swallowing. */}
      {runQuery.data && hits ? (
        <Surface variant="card">
          <Surface.Header>
            <h4 className="text-sm font-medium text-text">{t('SERVICE_CONSOLE.S3V.NEIGHBOURS')}</h4>
            {hits.queriedKey && (
              <p className="mt-1 text-xs text-text-secondary">
                {t('SERVICE_CONSOLE.S3V.QUERIED_KEY')}:{' '}
                <span className="font-mono">{hits.queriedKey}</span>
              </p>
            )}
          </Surface.Header>
          <Surface.Body>
            {hits.vectors.length === 0 ? (
              <p className="text-sm text-text-secondary">
                {t('SERVICE_CONSOLE.S3V.NO_NEIGHBOURS')}
              </p>
            ) : (
              <HitTable hits={hits.vectors} />
            )}
          </Surface.Body>
        </Surface>
      ) : (
        <ResultViewer result={runQuery.data} isLoading={false} error={runQuery.error} />
      )}
    </div>
  );
}

function HitTable({ hits }: { hits: S3VectorHit[] }) {
  const { t } = useI18n('settings');
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <caption className="sr-only">{t('SERVICE_CONSOLE.S3V.NEIGHBOURS_CAPTION')}</caption>
        <thead>
          <tr className="text-xs text-text-secondary">
            <th scope="col" className="py-2 pr-3 text-left font-medium">
              {t('SERVICE_CONSOLE.S3V.COL_KEY')}
            </th>
            <th scope="col" className="py-2 pr-3 text-right font-medium">
              {t('SERVICE_CONSOLE.S3V.COL_DISTANCE')}
            </th>
            <th scope="col" className="py-2 text-left font-medium">
              {t('SERVICE_CONSOLE.S3V.COL_METADATA')}
            </th>
          </tr>
        </thead>
        <tbody>
          {hits.map((hit) => (
            <tr key={hit.key} className="border-t border-surface-border">
              <th
                scope="row"
                className="max-w-[22rem] truncate py-2 pr-3 text-left font-normal font-mono text-text"
                title={hit.key}
              >
                {hit.key}
              </th>
              <td className="py-2 pr-3 text-right tabular-nums text-text">
                {hit.distance != null ? hit.distance.toFixed(4) : '—'}
              </td>
              <td className="max-w-[28rem] truncate py-2 font-mono text-xs text-text-secondary">
                {hit.metadata ? JSON.stringify(hit.metadata) : '—'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Stat({ label, value }: { label: string; value?: string }) {
  return (
    <div className="rounded-lg border border-surface-border bg-surface-variant p-3">
      <p className="text-xs text-text-secondary">{label}</p>
      <p className="mt-1 text-sm font-semibold text-text">{value ?? '—'}</p>
    </div>
  );
}
