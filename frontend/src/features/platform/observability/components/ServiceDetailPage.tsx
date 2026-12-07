/**
 * ServiceDetailPage — the per-service dashboard at `/platform/observability/$domain`.
 *
 * Three tabs over one domain, sharing a single window selector so every view is
 * brushed to the same span. The span lives in the URL (owned by the route) so a
 * zoom survives a refresh, can be shared, and arrives with the operator from the
 * platform timeline. Dragging across any chart on any tab zooms the whole page.
 *
 *
 *  - **Overview** is the existing {@link DomainDetailPanel} — band, issues, the
 *    domain-aggregated traffic/latency charts, the point-in-time queue table,
 *    self-test and external links. It stays the landing tab because "is this domain
 *    healthy, and why" is the first question.
 *  - **Functions** is the per-Lambda breakdown the aggregate cannot give: one card
 *    per function with its own traffic/latency/concurrency.
 *  - **Queues** is depth-over-time and oldest-age-over-time per queue — the history
 *    the platform queue table's live depth omits.
 *
 * Functions and Queues come from one extra read ({@link useServiceDetail}), scoped to
 * this domain and made only when their tab is first shown, so the common landing on
 * Overview costs nothing more than it did before. Deploy and alarm markers, filtered
 * to this domain, overlay the time-series charts so a regression lines up with the
 * deploy that caused it.
 */

import { useCallback, useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { ArrowLeft } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Tab, TabList, TabPanel, Tabs } from '@/shared/components/ui/primitives';
import type { TimelineMarker } from '@/shared/components/charts';
import { useServiceDetail, useTimelineMarkers } from '../api';
import type { ObservabilitySpan, ObservabilityWindow } from '../types';
import { isRange, makeRange, searchForSpan } from '../utils/span';
import { domainLabel } from '../utils/labels';
import { DomainDetailPanel } from './DomainDetailPanel';
import { ServiceFunctionsPanel } from './ServiceFunctionsPanel';
import { ServiceQueuesPanel } from './ServiceQueuesPanel';
import { TimeBrushContext } from './timeBrushContext';
import { WindowSelector } from './WindowSelector';
import { ZoomControls } from './ZoomControls';

export interface ServiceDetailPageProps {
  domain: string;
  accountId?: string;
  region?: string;
  namePrefix?: string;
  /** What every tab shows: a window label or a zoomed range. */
  span: ObservabilitySpan;
  /** The label a zoom started from; "Reset zoom" returns to it. */
  baseWindow: ObservabilityWindow;
  onSpanChange: (span: ObservabilitySpan, base: ObservabilityWindow) => void;
}

export function ServiceDetailPage({
  domain,
  accountId,
  region,
  namePrefix,
  span: window,
  baseWindow,
  onSpanChange,
}: ServiceDetailPageProps) {
  const { t } = useI18n('settings');
  const zoomed = isRange(window);
  const setWindow = (label: ObservabilityWindow) => onSpanChange(label, label);
  const zoomTo = useCallback(
    (span: ObservabilitySpan) => onSpanChange(span, baseWindow),
    [onSpanChange, baseWindow]
  );
  const brush = useCallback(
    (start: Date, end: Date) => zoomTo(makeRange(start.getTime(), end.getTime())),
    [zoomTo]
  );
  const [tab, setTab] = useState<string>('overview');

  // The heavy per-function/per-queue read is only issued once the operator opens a
  // tab that needs it — landing on Overview must stay as cheap as it was.
  const wantsDetail = tab === 'functions' || tab === 'queues';
  const detail = useServiceDetail(wantsDetail ? domain : '', window);

  // Deploy/alarm markers for the window, narrowed to this domain. Deploy markers
  // carry no subject (a stack name does not map to a domain), so they are kept for
  // every service as shared context; alarm markers are matched by subject.
  //
  // Gated on the same condition as the detail read, and that gate is load-bearing
  // rather than tidy: only the Functions and Queues charts draw markers, while this
  // request walks CloudFormation stack-event history — an account-wide-throttled API
  // measured stalling seconds per stack. Fetching it while the operator sits on
  // Overview would pay that cost for annotations nothing renders.
  const { data: markerData } = useTimelineMarkers(window, { enabled: wantsDetail });
  const markers = useMemo<TimelineMarker[]>(() => {
    const all = markerData?.markers ?? [];
    return all
      .filter((marker) => !marker.subject || marker.subject === domain)
      .map((marker) => ({
        kind: marker.kind,
        at: marker.at,
        label: marker.label,
        detail: marker.detail,
      }));
  }, [markerData, domain]);

  return (
    <div className="space-y-4 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <Link
            to="/platform/observability"
            search={searchForSpan(window, baseWindow)}
            className="inline-flex items-center gap-1.5 text-sm text-text-secondary hover:text-text"
          >
            <ArrowLeft aria-hidden="true" className="h-4 w-4" />
            {t('PLATFORM_OBSERVABILITY.DOMAIN.BACK')}
          </Link>
          <h1 className="text-lg font-semibold text-text" title={domain}>
            {domainLabel(t, domain)}
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ZoomControls span={window} onChange={zoomTo} onReset={() => setWindow(baseWindow)} />
          <WindowSelector value={zoomed ? undefined : window} onChange={setWindow} />
        </div>
      </div>
      <p className="text-xs text-text-secondary">{t('PLATFORM_OBSERVABILITY.ZOOM.HINT_CHARTS')}</p>

      <TimeBrushContext.Provider value={brush}>
        <Tabs
          aria-label={t('PLATFORM_OBSERVABILITY.SERVICE.TABS')}
          selectedKey={tab}
          onSelectionChange={(key) => setTab(String(key))}
        >
          <TabList aria-label={t('PLATFORM_OBSERVABILITY.SERVICE.TABS')}>
            <Tab id="overview">{t('PLATFORM_OBSERVABILITY.SERVICE.TAB_OVERVIEW')}</Tab>
            <Tab id="functions">{t('PLATFORM_OBSERVABILITY.SERVICE.TAB_FUNCTIONS')}</Tab>
            <Tab id="queues">{t('PLATFORM_OBSERVABILITY.SERVICE.TAB_QUEUES')}</Tab>
          </TabList>

          <TabPanel id="overview">
            <DomainDetailPanel
              domain={domain}
              window={window}
              accountId={accountId}
              region={region}
              namePrefix={namePrefix}
            />
          </TabPanel>

          <TabPanel id="functions">
            <ServiceFunctionsPanel
              functions={detail.data?.functions ?? []}
              isLoading={detail.isLoading}
              isError={detail.isError}
              markers={markers}
            />
          </TabPanel>

          <TabPanel id="queues">
            <ServiceQueuesPanel
              queues={detail.data?.queues ?? []}
              isLoading={detail.isLoading}
              isError={detail.isError}
              markers={markers}
            />
          </TabPanel>
        </Tabs>
      </TimeBrushContext.Provider>
    </div>
  );
}
