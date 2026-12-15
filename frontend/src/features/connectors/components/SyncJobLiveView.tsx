/**
 * SyncJobLiveView: one sync in the connector's Sync History, stage by stage.
 *
 * S3 Batch lists the bucket and calls the sync's intake Lambda (reserved
 * concurrency), which queues each object; the shared consumer reads the work queue
 * at its configured pace and hands objects to the connector's ingestion queue. The
 * view shows each stage, the drain estimate against the queues' 14-day retention,
 * the consumer's settings (editable live by platform operators: they apply to every
 * sync), and recent logs while the sync runs.
 */
import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { PermissionGate } from '@/authorization';
import { useI18n } from '@/i18n';
import { useSyncLogs, useSyncPipeline, useUpdateSyncConsumer } from '../api';
import { SyncFailures } from './SyncFailures';
import { WorkerSyncView } from './WorkerSyncView';
import type { SyncEngine } from '../model/sync';
import type { SyncConsumerSettings, SyncPipelineStage, SyncPipelineView } from '../types';

export interface SyncJobLiveViewProps {
  connectorId: string;
  jobId: string;
  /**
   * Which engine runs the connector's sync. A `worker` sync has no S3 Batch job: the
   * batch, pipeline and logs views answer 409 for it, so they are not asked for.
   */
  engine?: SyncEngine | null;
  /** The sync's history stats, shown for a worker sync. */
  stats?: Record<string, number | undefined>;
}

const fmt = (n: number | null | undefined) =>
  n === null || n === undefined ? '-' : n.toLocaleString('en-US');

function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '-';
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${Math.floor(seconds % 60)}s`;
  return `${Math.floor(seconds)}s`;
}

function stage<T extends SyncPipelineStage['id']>(view: SyncPipelineView, id: T) {
  return view.stages.find((s) => s.id === id) as Extract<SyncPipelineStage, { id: T }> | undefined;
}

function Stat({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-2 text-xs">
      <span className="text-text-secondary">{label}</span>
      <span className="font-mono text-text">{value}</span>
    </div>
  );
}

function StageCard({
  id,
  title,
  children,
}: {
  id: string;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <Surface variant="card" className="p-3 space-y-1 min-w-0" data-testid={`stage-${id}`}>
      <p className="text-xs font-semibold text-text">{title}</p>
      {children}
    </Surface>
  );
}

const EDITABLE: Array<keyof SyncConsumerSettings> = [
  'maxConcurrency',
  'batchSize',
  'batchingWindowSeconds',
  'lookupConcurrency',
  'reservedConcurrency',
];

/** i18n keys are SCREAMING_SNAKE_CASE; the settings' wire names are camelCase. */
const FIELD_LABEL: Partial<Record<keyof SyncConsumerSettings, string>> = {
  maxConcurrency: 'CONNECTORS.SYNC_LIVE.FIELD_MAX_CONCURRENCY',
  batchSize: 'CONNECTORS.SYNC_LIVE.FIELD_BATCH_SIZE',
  batchingWindowSeconds: 'CONNECTORS.SYNC_LIVE.FIELD_BATCHING_WINDOW_SECONDS',
  lookupConcurrency: 'CONNECTORS.SYNC_LIVE.FIELD_LOOKUP_CONCURRENCY',
  reservedConcurrency: 'CONNECTORS.SYNC_LIVE.FIELD_RESERVED_CONCURRENCY',
};

function ConsumerEditor({
  current,
  t,
}: {
  current: Partial<SyncConsumerSettings>;
  t: (k: string) => string;
}) {
  const update = useUpdateSyncConsumer();
  const [draft, setDraft] = useState<Record<string, string>>({});
  const value = (k: keyof SyncConsumerSettings) =>
    draft[k] ?? (current[k] === null || current[k] === undefined ? '' : String(current[k]));
  const change = () => {
    const out: Partial<SyncConsumerSettings> = {};
    for (const k of EDITABLE) {
      if (draft[k] === undefined) continue;
      const raw = draft[k].trim();
      const parsed = raw === '' ? null : Number(raw);
      if (parsed !== current[k]) (out as Record<string, number | null>)[k] = parsed;
    }
    return out;
  };
  const pending = change();
  return (
    <div className="space-y-2 pt-2 border-t border-border/40">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        {EDITABLE.map((k) => (
          <label key={k} className="text-xs text-text-secondary space-y-1">
            <span>{t(FIELD_LABEL[k] ?? k)}</span>
            <input
              type="number"
              min={0}
              aria-label={t(FIELD_LABEL[k] ?? k)}
              className="w-full rounded-md border border-border bg-surface-bg px-2 py-1 text-sm text-text"
              value={value(k)}
              onChange={(e) => setDraft((d) => ({ ...d, [k]: e.target.value }))}
            />
          </label>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          isDisabled={Object.keys(pending).length === 0 || update.isPending}
          isPending={update.isPending}
          onPress={() => update.mutate(pending, { onSuccess: () => setDraft({}) })}
        >
          {t('CONNECTORS.SYNC_LIVE.APPLY')}
        </Button>
        <span className="text-xs text-text-secondary">
          {t('CONNECTORS.SYNC_LIVE.APPLIES_TO_ALL')}
        </span>
      </div>
      {update.isError && (
        <p className="text-xs text-status-error-text">
          {(update.error as Error)?.message || t('CONNECTORS.SYNC_LIVE.APPLY_FAILED')}
        </p>
      )}
    </div>
  );
}

export function SyncJobLiveView({ connectorId, jobId, engine, stats }: SyncJobLiveViewProps) {
  if (engine === 'worker') {
    return <WorkerSyncView connectorId={connectorId} jobId={jobId} stats={stats ?? {}} />;
  }
  return <BatchSyncJobLiveView connectorId={connectorId} jobId={jobId} />;
}

function BatchSyncJobLiveView({ connectorId, jobId }: { connectorId: string; jobId: string }) {
  const { t } = useI18n(['settings', 'common']);
  const { data: view, isLoading, isError } = useSyncPipeline(connectorId, jobId);
  const live = view?.live ?? false;
  const { data: logs } = useSyncLogs(connectorId, jobId, live);

  if (isLoading) {
    return (
      <div className="flex justify-center p-4">
        <Spinner size="sm" />
      </div>
    );
  }
  if (isError || !view) {
    return (
      <p className="text-xs text-status-error-text p-2">{t('CONNECTORS.SYNC_LIVE.LOAD_FAILED')}</p>
    );
  }

  const batch = stage(view, 'batch');
  const intake = stage(view, 'intake');
  const work = stage(view, 'workQueue');
  const consumer = stage(view, 'consumer');
  const ingestion = stage(view, 'ingestion');
  const { progress, drain } = view;
  const pct = progress.total ? Math.round((progress.processed / progress.total) * 100) : 0;

  return (
    <div className="space-y-3 p-3 bg-surface-bg rounded-lg" data-testid="sync-live-view">
      <div data-testid="sync-progress" className="space-y-1">
        <div className="flex items-center justify-between text-xs">
          <span className="text-text">
            {t('CONNECTORS.SYNC_LIVE.PROCESSED')}: {fmt(progress.processed)} / {fmt(progress.total)}{' '}
            ({pct}%)
          </span>
          <span className="text-text-secondary">
            {t('CONNECTORS.SYNC_LIVE.ERRORS')}: {fmt(progress.errors)} ·{' '}
            {t('CONNECTORS.SYNC_LIVE.ELAPSED')}: {duration(view.elapsedSeconds)}
          </span>
        </div>
        <div className="h-1.5 w-full rounded bg-surface-variant overflow-hidden">
          <div className="h-full bg-primary" style={{ width: `${pct}%` }} />
        </div>
      </div>

      {live && (
        <>
          {drain.withinRetention === false && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md bg-status-warning-bg p-2 text-xs text-status-warning-text"
            >
              <AlertTriangle className="w-4 h-4 shrink-0" />
              <span>
                {t('CONNECTORS.SYNC_LIVE.RETENTION_WARNING', {
                  rate: drain.requiredRatePerSecond?.toFixed(1) ?? '-',
                })}
              </span>
            </div>
          )}
          <div className="grid gap-2 grid-cols-[repeat(auto-fit,minmax(11rem,1fr))]">
            <StageCard id="batch" title={t('CONNECTORS.SYNC_LIVE.STAGE_BATCH')}>
              <Stat label={t('CONNECTORS.DETAIL.STATUS')} value={batch?.status ?? '-'} />
              <Stat label={t('CONNECTORS.SYNC_LIVE.MODE')} value={view.manifestMode ?? '-'} />
            </StageCard>
            <StageCard id="intake" title={t('CONNECTORS.SYNC_LIVE.STAGE_INTAKE')}>
              <Stat
                label={t('CONNECTORS.SYNC_LIVE.RESERVED')}
                value={fmt(intake?.reservedConcurrency)}
              />
              <Stat
                label={t('CONNECTORS.DETAIL.STATUS')}
                value={
                  intake?.exists
                    ? t('CONNECTORS.SYNC_LIVE.ACTIVE')
                    : t('CONNECTORS.SYNC_LIVE.RELEASED')
                }
              />
            </StageCard>
            <StageCard id="workQueue" title={t('CONNECTORS.SYNC_LIVE.STAGE_WORK')}>
              <Stat label={t('CONNECTORS.SYNC_LIVE.BACKLOG')} value={fmt(work?.backlog)} />
              <Stat label={t('CONNECTORS.SYNC_LIVE.IN_FLIGHT')} value={fmt(work?.inFlight)} />
              <Stat
                label={t('CONNECTORS.SYNC_LIVE.OLDEST')}
                value={duration(work?.oldestAgeSeconds)}
              />
              <Stat label={t('CONNECTORS.SYNC_LIVE.DEAD_LETTER')} value={fmt(work?.deadLetter)} />
            </StageCard>
            <StageCard id="consumer" title={t('CONNECTORS.SYNC_LIVE.STAGE_CONSUMER')}>
              <Stat
                label={t('CONNECTORS.SYNC_LIVE.FIELD_MAX_CONCURRENCY')}
                value={fmt(consumer?.maxConcurrency)}
              />
              <Stat
                label={t('CONNECTORS.SYNC_LIVE.FIELD_BATCH_SIZE')}
                value={fmt(consumer?.batchSize)}
              />
              <Stat
                label={t('CONNECTORS.SYNC_LIVE.RATE')}
                value={drain.ratePerSecond === null ? '-' : `${drain.ratePerSecond.toFixed(1)}/s`}
              />
            </StageCard>
            <StageCard id="ingestion" title={t('CONNECTORS.SYNC_LIVE.STAGE_INGESTION')}>
              <Stat label={t('CONNECTORS.SYNC_LIVE.BACKLOG')} value={fmt(ingestion?.backlog)} />
              <Stat
                label={t('CONNECTORS.SYNC_LIVE.OLDEST')}
                value={duration(ingestion?.oldestAgeSeconds)}
              />
            </StageCard>
          </div>
          <div className="flex flex-wrap gap-x-4 text-xs text-text-secondary">
            <span>
              {t('CONNECTORS.SYNC_LIVE.ETA')}: {duration(drain.etaSeconds)}
            </span>
            <span>
              {t('CONNECTORS.SYNC_LIVE.RETENTION_LEFT')}: {duration(drain.retentionLeftSeconds)}
            </span>
          </div>
          {consumer && (
            <PermissionGate action="execute" subject="Platform">
              <ConsumerEditor current={consumer} t={t} />
            </PermissionGate>
          )}
          <div data-testid="sync-logs" className="space-y-1">
            <p className="text-xs font-semibold text-text">{t('CONNECTORS.SYNC_LIVE.LOGS')}</p>
            <pre className="max-h-48 overflow-auto rounded-md bg-surface p-2 text-[11px] leading-snug text-text-secondary">
              {(logs?.lines ?? []).length === 0
                ? t('CONNECTORS.SYNC_LIVE.NO_LOGS')
                : logs!.lines
                    .map(
                      (l) =>
                        `${new Date(l.timestamp).toISOString().slice(11, 19)} [${l.source}] ${l.message}`
                    )
                    .join('\n')}
            </pre>
          </div>
        </>
      )}
      {!live && view.statusMessage && (
        <p className="text-xs text-text-secondary">{view.statusMessage}</p>
      )}
      <SyncFailures connectorId={connectorId} jobId={jobId} errorCount={progress.errors} />
    </div>
  );
}
