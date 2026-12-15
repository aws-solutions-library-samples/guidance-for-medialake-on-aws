/**
 * ConnectorSourcesSection — the sources a live-source connector watches.
 *
 * Offered by the `sources` capability, never by connector type. Each watched source is
 * one asset: the list shows its label and ref, whether it is still being recorded (Live /
 * Stalled; a complete source is unmarked, like any asset), how far it has grown and when it was last observed, the observation's
 * error if the last one failed, and a link to the asset once it is registered. Where the
 * connector's worker records them, it also shows how far the head lags behind now (with
 * the store's own update age beneath, so a misread media clock shows as a gap between the
 * two rather than as lag), the last success and failures in a row. How far the source's
 * derived assets are registered, how far it is announced for analysis and how far its
 * timeline reaches are read from the source's asset (`derivedRanges`,
 * `mediaTimeline.windowCursor` and `.head`), which the TAMS pipelines write; the Head cell
 * shows the media the connector published beside the timeline the asset holds. Sources
 * are added through {@link AddSourceDialog} and removed after a confirmation — the
 * asset is kept either way. When the connector type declares `sourceParameters`, each
 * row also shows the source's settings and opens {@link SourceSettingsDialog} to change
 * them.
 *
 * The list re-reads itself every 15 s while any source is still growing.
 */

import { useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import {
  AlertTriangle,
  ExternalLink,
  History,
  Plus,
  RefreshCw,
  Settings2,
  Trash2,
} from 'lucide-react';
import { ApiError } from '@/shared/api';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { Button, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { LivenessBadge } from '@/shared/components/live/LivenessBadge';
import { isLiveness } from '@/shared/components/live/liveness';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import { useConnectorSources, useTriggerSourceSync, useUnwatchSource } from '../../api/sources';
import type { Capability, ConnectorSource } from '../../types';
import { eventPackageFor } from '../../config/eventPackages';
import { useEventPackageState, type EventPackageState } from '../../api/eventPackage';
import { EventPackageNotice } from '../EventPackageNotice';
import { ReprocessSourceDialog } from './ReprocessSourceDialog';
import { ConnectorSettingsList } from '../ConnectorSettingsList';
import { AddSourceDialog } from './AddSourceDialog';
import { AvailableFrom } from './AvailableFrom';
import { SourceSettingsDialog } from './SourceSettingsDialog';
import { sourceFormParameters, type SourceDeclaration } from './sourceDeclaration';
import { sourcesKeys } from '../../model/typePages';
import { nsToEpochMs } from './sourceTime';
import { durationParts } from './sourceStats';
import {
  derivationIntervalSeconds,
  eventsWaiting,
  useSourceAssetProgress,
} from './sourceAssetProgress';

export interface ConnectorSourcesSectionProps {
  connectorId: string;
  /** The connector type's declaration; its `sourceParameters` give each source settings. */
  declaration?: SourceDeclaration | null;
  /** The connector's type; with `publish_events`, names the package its events need. */
  connectorType?: string | null;
  /** The capabilities of the version the connector runs. */
  capabilities?: readonly Capability[] | null;
  /**
   * The connector's read integration when its version declares `source_preview`, so Add
   * source can preview a source before watching it; absent otherwise.
   */
  previewIntegrationId?: string | null;
  /**
   * Offer "Sync" on each source (a type that runs its own sync in its worker). The
   * parent turns it off while the connector cannot sync (paused, or already syncing).
   */
  canSyncSources?: boolean;
  /** Called with the sync's id once a source's sync has started. */
  onSyncStarted?: (syncId: string) => void;
}

/** Relative time with the absolute one on the tooltip; '-' when absent. */
function When({ epochMs }: { epochMs: number | null }) {
  if (epochMs == null || Number.isNaN(epochMs)) {
    return <span className="text-text-secondary">-</span>;
  }
  return <span title={new Date(epochMs).toLocaleString()}>{formatRelativeTime(epochMs)}</span>;
}

/** Media the connector published (the source's head) and how far the asset's timeline reaches. */
function HeadCell({ source }: { source: ConnectorSource }) {
  const { t } = useI18n(['settings']);
  const { timelineHead } = useSourceAssetProgress(source.assetId);
  const published = nsToEpochMs(source.head);
  const timeline = nsToEpochMs(timelineHead);
  return (
    <>
      <When epochMs={published} />
      {published != null && !Number.isNaN(published) && (
        <p className="text-[11px]" data-testid="connector-source-published-until">
          {t('CONNECTORS.SOURCES.PUBLISHED_UNTIL', { time: formatRelativeTime(published) })}
        </p>
      )}
      {timeline != null && !Number.isNaN(timeline) && (
        <p className="text-[11px]" data-testid="connector-source-timeline-until">
          {t('CONNECTORS.SOURCES.TIMELINE_UNTIL', { time: formatRelativeTime(timeline) })}
        </p>
      )}
    </>
  );
}

/** The first installed pipeline's id, for "View pipeline runs". */
function firstPipelineId(state: EventPackageState): string | null {
  if (state.kind !== 'installed') return null;
  return Object.values(state.pipelineIds)[0] ?? null;
}

/**
 * "Derived assets up to": the latest end of the asset's derived ranges, each rule's
 * "registered up to" beneath, and the waiting warning when published media is more than
 * one range ahead while the package is installed.
 */
function DerivedUntilCell({
  source,
  packageState,
}: {
  source: ConnectorSource;
  packageState: EventPackageState | null;
}) {
  const { t } = useI18n(['settings']);
  const { derivedUntil, derivedRanges, timelineStart } = useSourceAssetProgress(source.assetId);
  const installed = packageState?.kind === 'installed' && packageState.missing.length === 0;
  const waiting =
    installed &&
    eventsWaiting(
      source.head,
      derivedUntil,
      timelineStart,
      derivationIntervalSeconds(source.config)
    );
  const runsPipelineId = packageState ? firstPipelineId(packageState) : null;
  return (
    <>
      <When epochMs={nsToEpochMs(derivedUntil)} />
      {packageState &&
        derivedRanges.map((range) => {
          const until = nsToEpochMs(range.until);
          if (until == null) return null;
          return (
            <p
              key={range.ruleId}
              className="text-[11px]"
              title={range.ruleId}
              data-testid="connector-source-registered-until"
            >
              {t('CONNECTORS.TAMS_PACKAGE.REGISTERED_UNTIL', {
                time: formatRelativeTime(until),
              })}
            </p>
          );
        })}
      {waiting && (
        <p
          className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-warning"
          data-testid="connector-source-waiting"
        >
          <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
          {t('CONNECTORS.TAMS_PACKAGE.WAITING')}
          {runsPipelineId && (
            <Link
              to={'/workflows/executions' as string}
              search={{ pipelineId: runsPipelineId } as never}
              className="text-primary hover:underline"
              data-testid="connector-source-view-runs"
            >
              {t('CONNECTORS.TAMS_PACKAGE.VIEW_RUNS')}
            </Link>
          )}
        </p>
      )}
    </>
  );
}

/** "Process again from" starts one derived range before the latest registered end. */
function ReprocessButton({
  source,
  onOpen,
}: {
  source: ConnectorSource;
  onOpen: (source: ConnectorSource, defaultSince: string | null) => void;
}) {
  const { t } = useI18n(['settings']);
  const { derivedUntil, timelineStart } = useSourceAssetProgress(source.assetId);
  const interval = derivationIntervalSeconds(source.config);
  let defaultSince = derivedUntil ?? timelineStart;
  if (derivedUntil && interval) {
    const back = BigInt(derivedUntil) - BigInt(Math.trunc(interval)) * 1_000_000_000n;
    defaultSince = (back > 0n ? back : 0n).toString();
  }
  return (
    <Button
      size="sm"
      variant="ghost"
      onPress={() => onOpen(source, defaultSince)}
      aria-label={t('CONNECTORS.TAMS_PACKAGE.REPROCESS_ARIA', {
        label: source.label || source.sourceRef,
      })}
      data-testid="connector-source-reprocess-btn"
    >
      <History className="h-3.5 w-3.5" aria-hidden="true" />
    </Button>
  );
}

/** "Analysed up to": the asset timeline's window cursor. */
function AnalysedUntilCell({ assetId }: { assetId?: string | null }) {
  const { analysedUntil } = useSourceAssetProgress(assetId);
  return <When epochMs={nsToEpochMs(analysedUntil)} />;
}

export function ConnectorSourcesSection({
  connectorId,
  declaration,
  connectorType,
  capabilities,
  previewIntegrationId,
  canSyncSources = false,
  onSyncStarted,
}: ConnectorSourcesSectionProps) {
  const { t } = useI18n(['settings', 'common']);
  const words = sourcesKeys(connectorType);
  const { data: sources, isLoading, isError } = useConnectorSources(connectorId);
  const unwatchSource = useUnwatchSource();
  const syncSource = useTriggerSourceSync();
  const handleSyncSource = (source: ConnectorSource) => {
    const label = source.label || source.sourceRef;
    syncSource.mutate(
      { connectorId, sourceRef: source.sourceRef },
      {
        onSuccess: ({ syncId }) => {
          toast.success(t('CONNECTORS.SOURCES.TOAST.SYNC_STARTED', { label }));
          onSyncStarted?.(syncId);
        },
        onError: (error) =>
          toast.error(
            ApiError.isApiError(error) && error.message
              ? error.message
              : t('CONNECTORS.SOURCES.TOAST.SYNC_FAILED')
          ),
      }
    );
  };
  const [isAddOpen, setIsAddOpen] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<ConnectorSource | null>(null);
  const [settingsTarget, setSettingsTarget] = useState<ConnectorSource | null>(null);
  const [reprocessTarget, setReprocessTarget] = useState<{
    source: ConnectorSource;
    defaultSince: string | null;
  } | null>(null);
  const eventPackage = eventPackageFor(connectorType, capabilities);
  const packageState = useEventPackageState(eventPackage);
  const sourceParameters = useMemo(() => sourceFormParameters(declaration), [declaration]);
  const formatDuration = (seconds: number) => {
    const { value, unit } = durationParts(seconds);
    return t(`CONNECTORS.SOURCES.DURATION.${unit}`, { value });
  };

  const watchedRefs = useMemo(
    () => new Set((sources ?? []).map((source) => source.sourceRef)),
    [sources]
  );
  const availableFromByRef = useMemo(
    () =>
      new Map(
        (sources ?? []).flatMap((source) =>
          source.availableFrom ? [[source.sourceRef, source.availableFrom] as const] : []
        )
      ),
    [sources]
  );

  const handleConfirmRemove = () => {
    if (!removeTarget) return;
    const target = removeTarget;
    unwatchSource.mutate(
      { connectorId, sourceRef: target.sourceRef },
      {
        onSuccess: () => {
          toast.success(
            t('CONNECTORS.SOURCES.TOAST.REMOVED', { label: target.label || target.sourceRef })
          );
          setRemoveTarget(null);
        },
        onError: () => toast.error(t('CONNECTORS.SOURCES.TOAST.REMOVE_FAILED')),
      }
    );
  };

  return (
    <section className="space-y-4 pt-4" data-testid="connector-sources">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h3 className="text-sm font-medium text-text">{t(words.title)}</h3>
          <p className="text-xs text-text-secondary">{t(words.desc)}</p>
        </div>
        <PermissionGate action="update" subject="Connector">
          <Button size="sm" onPress={() => setIsAddOpen(true)} data-testid="add-source-btn">
            <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
            {t(words.add)}
          </Button>
        </PermissionGate>
      </div>

      {eventPackage && <EventPackageNotice pkg={eventPackage} state={packageState} />}

      {isLoading ? (
        <div className="flex justify-center py-8">
          <Spinner />
        </div>
      ) : isError ? (
        <p className="py-6 text-center text-sm text-danger" role="alert">
          {t(words.loadFailed)}
        </p>
      ) : !sources || sources.length === 0 ? (
        <div className="py-10 text-center">
          <p className="text-sm text-text-secondary">{t(words.empty)}</p>
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm" role="table">
            <thead>
              <tr className="border-b border-border text-left">
                <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                  {t(words.colSource)}
                </th>
                {words.liveColumns && (
                  <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                    {t('CONNECTORS.SOURCES.COL_STATE')}
                  </th>
                )}
                {words.liveColumns && (
                  <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                    {t('CONNECTORS.SOURCES.COL_HEAD')}
                  </th>
                )}
                {words.liveColumns && (
                  <th
                    className="pb-2 pr-4 text-xs font-medium text-text-secondary"
                    title={t('CONNECTORS.SOURCES.LAG_HINT')}
                  >
                    {t('CONNECTORS.SOURCES.COL_LAG')}
                  </th>
                )}
                <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                  {t('CONNECTORS.SOURCES.COL_OBSERVED')}
                </th>
                <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                  {t('CONNECTORS.SOURCES.COL_SUCCEEDED')}
                </th>
                {words.liveColumns && (
                  <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                    {t('CONNECTORS.SOURCES.COL_DERIVED')}
                  </th>
                )}
                {words.liveColumns && (
                  <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                    {t('CONNECTORS.SOURCES.COL_ANALYSED')}
                  </th>
                )}
                <th className="pb-2 text-xs font-medium text-text-secondary">
                  {t('common:LABELS.ACTIONS')}
                </th>
              </tr>
            </thead>
            <tbody>
              {sources.map((source) => (
                <tr
                  key={source.sourceRef}
                  className="border-b border-border/50 align-top last:border-0"
                  data-testid="connector-source-row"
                  data-source-ref={source.sourceRef}
                >
                  <td className="py-3 pr-4">
                    <p className="text-sm font-medium text-text">
                      {source.label || source.sourceRef}
                    </p>
                    <p className="font-mono text-[11px] text-text-secondary">{source.sourceRef}</p>
                    <AvailableFrom ns={source.availableFrom} />
                    {sourceParameters.length > 0 && (
                      <ConnectorSettingsList
                        parameters={sourceParameters}
                        config={source.config}
                        variant="compact"
                        skipEmpty="all"
                        className="mt-1"
                        data-testid="connector-source-settings"
                      />
                    )}
                    {source.error && (
                      <p
                        className="mt-1 flex items-start gap-1 text-xs text-danger"
                        data-testid="connector-source-error"
                      >
                        <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                        <span>
                          <span className="font-mono">{source.error.code}</span>
                          {source.error.message ? `: ${source.error.message}` : ''}
                        </span>
                      </p>
                    )}
                  </td>
                  {words.liveColumns && (
                    <td className="py-3 pr-4">
                      {isLiveness(source.liveness) ? (
                        <LivenessBadge liveness={source.liveness} size="xs" />
                      ) : (
                        <span className="text-xs text-text-secondary">
                          {t('CONNECTORS.SOURCES.PENDING')}
                        </span>
                      )}
                    </td>
                  )}
                  {words.liveColumns && (
                    <td
                      className="py-3 pr-4 text-xs text-text-secondary"
                      data-testid="connector-source-head"
                    >
                      <HeadCell source={source} />
                    </td>
                  )}
                  {words.liveColumns && (
                    <td
                      className="py-3 pr-4 text-xs text-text-secondary"
                      data-testid="connector-source-lag"
                    >
                      {source.headLagSeconds != null ? (
                        <span className="text-text">{formatDuration(source.headLagSeconds)}</span>
                      ) : (
                        <span>-</span>
                      )}
                      {source.storeAgeSeconds != null && (
                        <p className="text-[11px]" data-testid="connector-source-store-age">
                          {t('CONNECTORS.SOURCES.LAG_STORE_AGE', {
                            age: formatDuration(source.storeAgeSeconds),
                          })}
                        </p>
                      )}
                    </td>
                  )}
                  <td className="py-3 pr-4 text-xs text-text-secondary">
                    <When epochMs={source.observedAt ? Date.parse(source.observedAt) : null} />
                  </td>
                  <td className="py-3 pr-4 text-xs text-text-secondary">
                    <When epochMs={source.succeededAt ? Date.parse(source.succeededAt) : null} />
                    {source.failureCount != null && source.failureCount > 0 && (
                      <p
                        className="text-[11px] text-status-error-text"
                        data-testid="connector-source-failures-in-a-row"
                      >
                        {t('CONNECTORS.SOURCES.FAILURES_IN_A_ROW', { count: source.failureCount })}
                      </p>
                    )}
                  </td>
                  {words.liveColumns && (
                    <td
                      className="py-3 pr-4 text-xs text-text-secondary"
                      data-testid="connector-source-derived-until"
                    >
                      <DerivedUntilCell
                        source={source}
                        packageState={eventPackage ? packageState : null}
                      />
                    </td>
                  )}
                  {words.liveColumns && (
                    <td
                      className="py-3 pr-4 text-xs text-text-secondary"
                      data-testid="connector-source-analysed-until"
                    >
                      <AnalysedUntilCell assetId={source.assetId} />
                    </td>
                  )}
                  <td className="py-3">
                    <div className="flex items-center gap-1">
                      {source.assetId && (
                        <Link
                          to="/assets/$assetId"
                          params={{ assetId: source.assetId }}
                          className="inline-flex items-center gap-1 rounded px-2 py-1 text-xs text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                          data-testid="connector-source-asset-link"
                        >
                          <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          {t('CONNECTORS.SOURCES.OPEN_ASSET')}
                        </Link>
                      )}
                      {eventPackage && (
                        <PermissionGate action="update" subject="Connector">
                          <ReprocessButton
                            source={source}
                            onOpen={(target, defaultSince) =>
                              setReprocessTarget({ source: target, defaultSince })
                            }
                          />
                        </PermissionGate>
                      )}
                      {canSyncSources && (
                        <PermissionGate action="update" subject="Connector">
                          <Button
                            size="sm"
                            variant="ghost"
                            onPress={() => handleSyncSource(source)}
                            isDisabled={syncSource.isPending}
                            aria-label={t('CONNECTORS.SOURCES.SYNC_ARIA', {
                              label: source.label || source.sourceRef,
                            })}
                            data-testid="connector-source-sync-btn"
                          >
                            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                          </Button>
                        </PermissionGate>
                      )}
                      {sourceParameters.length > 0 && (
                        <PermissionGate action="update" subject="Connector">
                          <Button
                            size="sm"
                            variant="ghost"
                            onPress={() => setSettingsTarget(source)}
                            aria-label={t('CONNECTORS.SOURCES.SETTINGS_ARIA', {
                              label: source.label || source.sourceRef,
                            })}
                            data-testid="connector-source-settings-btn"
                          >
                            <Settings2 className="h-3.5 w-3.5" aria-hidden="true" />
                          </Button>
                        </PermissionGate>
                      )}
                      <PermissionGate action="update" subject="Connector">
                        <Button
                          size="sm"
                          variant="ghost"
                          onPress={() => setRemoveTarget(source)}
                          className="text-danger"
                          aria-label={t(words.removeAria, {
                            label: source.label || source.sourceRef,
                          })}
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        </Button>
                      </PermissionGate>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {isAddOpen && (
        <AddSourceDialog
          connectorId={connectorId}
          isOpen={isAddOpen}
          onClose={() => setIsAddOpen(false)}
          watchedRefs={watchedRefs}
          availableFromByRef={availableFromByRef}
          declaration={declaration}
          wording={words}
          integrationId={previewIntegrationId}
        />
      )}

      {reprocessTarget && (
        <ReprocessSourceDialog
          connectorId={connectorId}
          source={reprocessTarget.source}
          defaultSince={reprocessTarget.defaultSince}
          onClose={() => setReprocessTarget(null)}
        />
      )}

      {settingsTarget && declaration && (
        <SourceSettingsDialog
          connectorId={connectorId}
          declaration={declaration}
          source={settingsTarget}
          wording={words}
          isOpen
          onClose={() => setSettingsTarget(null)}
        />
      )}

      <Dialog
        isOpen={removeTarget !== null}
        onClose={() => setRemoveTarget(null)}
        size="md"
        aria-label={t(words.removeTitle)}
      >
        <h2 className="mb-2 text-lg font-semibold text-text">{t(words.removeTitle)}</h2>
        <p className="text-sm text-text-secondary">
          {t(words.removeDesc, {
            label: removeTarget?.label || removeTarget?.sourceRef || '',
          })}
        </p>
        <div className="mt-6 flex justify-end gap-2">
          <Button
            variant="ghost"
            onPress={() => setRemoveTarget(null)}
            isDisabled={unwatchSource.isPending}
          >
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="danger"
            onPress={handleConfirmRemove}
            isDisabled={unwatchSource.isPending}
            data-testid="confirm-remove-source"
          >
            {t(words.removeConfirm)}
          </Button>
        </div>
      </Dialog>
    </section>
  );
}
