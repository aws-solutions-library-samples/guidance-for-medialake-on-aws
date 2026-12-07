/**
 * PlatformTimeline — the primary view.
 *
 * One coloured strip per domain on a shared time axis, the platform rollup on top,
 * and deploy/alarm markers above them. This is the whole reason the feature exists
 * in this shape rather than as a grid of status cards: a grid answers "what is
 * broken", and this answers that plus "when did it start" and "what changed at the
 * same time" — the third being the one an incident actually turns on, and the one
 * the CloudWatch console cannot show.
 *
 * The chart is paired with a visually-hidden table of each domain's current band.
 * The SVG carries one `role="img"` label, which is right for the *picture* but
 * leaves a screen-reader user with nothing to scan — 25 rows of state summarised as
 * "Platform timeline". The table is the text alternative for the data itself; the
 * per-segment focus stops in the chart are the alternative for the interaction.
 */

import { useCallback, useMemo } from 'react';
import { RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { StatusTimeline, type BandSeries, type TimelineMarker } from '@/shared/components/charts';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { BAND_COLOR_TOKENS, bandLabelKey, resolveBand } from '@/shared/types/health';
import { formatDateTime, formatTime as formatTimeOfDay } from '@/shared/utils/format';
import { useRefreshObservability, useTimeline, useTimelineMarkers } from '../api';
import {
  PLATFORM_ROW_ID,
  type ObservabilitySpan,
  type ObservabilityWindow,
  type TimelineSegment,
} from '../types';
import { isRange, makeRange, spanBounds } from '../utils/span';
import { domainLabel, issueTypeLabel } from '../utils/labels';
import { BandBadge } from './BandBadge';
import { ObservedAt } from './ObservedAt';
import { WindowSelector } from './WindowSelector';
import { ZoomControls } from './ZoomControls';

/**
 * Bands rendered as diagonal hatching rather than solid colour.
 *
 * `unknown` is the absence of a measurement, not a measurement, and that is the
 * distinction an operator can least afford to guess from hue alone — grey-vs-green
 * is invisible to a colour-blind reader and easy to misread for everyone else. The
 * texture carries it independently of colour, which is what the plan's "hatched
 * rather than coloured" requirement was for.
 */
const HATCHED_BANDS = ['unknown'] as const;

export interface PlatformTimelineProps {
  /** What the timeline shows: a window label, or a zoomed range. */
  window: ObservabilitySpan;
  /** The label a zoom started from; "Reset zoom" returns to it. */
  baseWindow: ObservabilityWindow;
  onWindowChange: (window: ObservabilityWindow) => void;
  /**
   * Zoom to a range, from a drag across the strips or the zoom buttons. The page
   * refetches at the finer bucket period the server picks for the narrower span.
   */
  onSpanChange: (span: ObservabilitySpan) => void;
  /** Drill into a domain, optionally anchored to the clicked instant. */
  onSelectDomain?: (domain: string, at?: string) => void;
}

export function PlatformTimeline({
  window,
  baseWindow,
  onWindowChange,
  onSpanChange,
  onSelectDomain,
}: PlatformTimelineProps) {
  const { t } = useI18n('settings');
  const zoomed = isRange(window);
  const { data, isLoading, isFetching, isError } = useTimeline(window);
  // Markers arrive on their own request and are overlaid when they land. Their
  // loading and error states are deliberately not surfaced: they are annotation, and
  // the bands are the answer — a spinner or an error row for a missing annotation
  // would imply the chart below it is untrustworthy when it is not. `isFetching`
  // below intentionally tracks the bands only, for the same reason.
  const { data: markerData } = useTimelineMarkers(window);
  const refresh = useRefreshObservability();

  const series = useMemo<BandSeries[]>(() => {
    if (!data) return [];
    return data.rows.map((row) => ({
      id: row.id,
      label:
        row.id === PLATFORM_ROW_ID
          ? t('PLATFORM_OBSERVABILITY.TIMELINE.PLATFORM_ROW')
          : domainLabel(t, row.id),
      emphasis: row.id === PLATFORM_ROW_ID,
      segments: row.segments.map((segment) => ({
        band: segment.band,
        start: segment.start,
        end: segment.end,
      })),
    }));
  }, [data, t]);

  const handleSelect = useCallback(
    (rowId: string, segment: { start: string }) => {
      // The rollup row is not a place: clicking it should not navigate to a
      // non-existent "platform" domain detail page.
      if (rowId === PLATFORM_ROW_ID) return;
      onSelectDomain?.(rowId, segment.start);
    },
    [onSelectDomain]
  );

  // Alarm markers carry the domain whose tagged alarm fired, so the chart can draw
  // them on that service's row and drill into it. The rollup row is never a
  // subject; a subject with no row on this chart is dropped by the chart itself.
  const markers = useMemo<TimelineMarker[]>(
    () =>
      (markerData?.markers ?? []).map((marker) => ({
        kind: marker.kind,
        at: marker.at,
        label: marker.label,
        detail: marker.detail,
        subject: marker.subject && marker.subject !== PLATFORM_ROW_ID ? marker.subject : undefined,
      })),
    [markerData]
  );

  const handleSelectMarker = useCallback(
    (rowId: string, marker: TimelineMarker) => onSelectDomain?.(rowId, marker.at),
    [onSelectDomain]
  );

  const handleBrush = useCallback(
    (start: Date, end: Date) => onSpanChange(makeRange(start.getTime(), end.getTime())),
    [onSpanChange]
  );

  /** The span in words, for the chart's accessible name. */
  const spanText = useMemo(() => {
    if (!zoomed) return window;
    const { start, end } = spanBounds(window);
    return `${formatDateTime(new Date(start).toISOString())} – ${formatDateTime(new Date(end).toISOString())}`;
  }, [window, zoomed]);

  const platformRow = data?.rows.find((row) => row.id === PLATFORM_ROW_ID);
  const formatBand = useCallback(
    (band: string) => t(`common:HEALTH.BAND.${bandLabelKey(resolveBand(band))}`),
    [t]
  );

  return (
    <Surface variant="panel">
      <Surface.Header>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <h2 className="text-base font-medium text-text">
              {t('PLATFORM_OBSERVABILITY.TIMELINE.TITLE')}
            </h2>
            {platformRow && <BandBadge band={platformRow.current} showDot />}
          </div>
          <div className="flex items-center gap-2">
            <ZoomControls
              span={window}
              onChange={onSpanChange}
              onReset={() => onWindowChange(baseWindow)}
              disabled={isFetching}
            />
            <WindowSelector
              value={zoomed ? undefined : window}
              onChange={onWindowChange}
              disabled={isFetching}
            />
            <Button
              size="sm"
              variant="outline"
              onPress={() => refresh()}
              isDisabled={isFetching}
              aria-label={t('PLATFORM_OBSERVABILITY.REFRESH')}
            >
              <RefreshCw
                aria-hidden="true"
                className={`h-4 w-4 ${isFetching ? 'animate-spin' : ''}`}
              />
            </Button>
          </div>
        </div>
        <p className="mt-1 text-sm text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.TIMELINE.DESC')} {t('PLATFORM_OBSERVABILITY.ZOOM.HINT')}
        </p>
      </Surface.Header>

      <Surface.Body>
        {isLoading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-sm text-text-secondary">
            <Spinner size="sm" />
            {t('PLATFORM_OBSERVABILITY.LOADING')}
          </div>
        ) : isError ? (
          <p className="py-10 text-center text-sm text-danger">
            {t('PLATFORM_OBSERVABILITY.LOAD_FAILED')}
          </p>
        ) : (
          <>
            <StatusTimeline
              series={series}
              periodSeconds={data?.periodSeconds ?? 300}
              start={data?.start ?? new Date().toISOString()}
              end={data?.end ?? new Date().toISOString()}
              markers={markers}
              colorForBand={(band) => BAND_COLOR_TOKENS[resolveBand(band)]}
              hatchedBands={HATCHED_BANDS}
              onSelectSegment={onSelectDomain ? handleSelect : undefined}
              onSelectMarker={onSelectDomain ? handleSelectMarker : undefined}
              onBrush={handleBrush}
              ariaLabel={t('PLATFORM_OBSERVABILITY.TIMELINE.ARIA', { window: spanText })}
              emptyLabel={t('PLATFORM_OBSERVABILITY.TIMELINE.EMPTY')}
              formatBand={formatBand}
              // Locale-aware, from the shared formatters — the chart's fallback uses
              // the browser locale, which drifts from the selected UI language.
              formatTime={(iso) => formatDateTime(iso)}
              formatTick={(date) =>
                formatTimeOfDay(date, {
                  month: 'short',
                  day: 'numeric',
                  hour: '2-digit',
                  minute: '2-digit',
                })
              }
            />
            <BandLegend />
            {data && <CurrentStateTable rows={data.rows} formatBand={formatBand} />}
            {data && <ObservedAt at={data.observedAt} showTimeZone />}
          </>
        )}
      </Surface.Body>
    </Surface>
  );
}

/**
 * The legend is not optional decoration.
 *
 * Without it the strips are four unlabelled colours, and the distinction that
 * matters most — grey `unknown` meaning "nothing has told us this works" versus
 * green `healthy` meaning "we measured it" — is the least guessable of the four.
 * The `unknown` swatch is striped like its strips, so the legend teaches the
 * texture as well as the colour.
 */
function BandLegend() {
  const { t } = useI18n('settings');
  const bands = ['healthy', 'degraded', 'error', 'unknown'] as const;

  return (
    <ul className="mt-3 flex flex-wrap gap-4 text-xs text-text-secondary">
      {bands.map((band) => (
        <li key={band} className="flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className="inline-block h-2.5 w-2.5 rounded-sm"
            style={
              (HATCHED_BANDS as readonly string[]).includes(band)
                ? {
                    backgroundImage: `repeating-linear-gradient(45deg, ${BAND_COLOR_TOKENS[band]} 0 2px, transparent 2px 5px)`,
                  }
                : { backgroundColor: BAND_COLOR_TOKENS[band] }
            }
          />
          {t(`common:HEALTH.BAND.${bandLabelKey(band)}`)}
        </li>
      ))}
    </ul>
  );
}

/**
 * The text alternative for the chart's data: current band per domain, plus issues.
 *
 * Visually hidden rather than rendered twice — sighted users have the strips, and a
 * second visible table would say the same thing louder. It reports the *current*
 * state only: history is what the picture is uniquely good at, and a cell per bucket
 * per domain would be a wall of words nobody could navigate.
 */
function CurrentStateTable({
  rows,
  formatBand,
}: {
  rows: Array<{ id: string; current: string; issues: Array<{ type: string; message: string }> }>;
  formatBand: (band: string) => string;
}) {
  const { t } = useI18n('settings');

  return (
    <table className="sr-only">
      <caption>{t('PLATFORM_OBSERVABILITY.TIMELINE.SUMMARY_TABLE')}</caption>
      <thead>
        <tr>
          <th scope="col">{t('PLATFORM_OBSERVABILITY.TIMELINE.SUMMARY_COL_DOMAIN')}</th>
          <th scope="col">{t('PLATFORM_OBSERVABILITY.TIMELINE.SUMMARY_COL_BAND')}</th>
          <th scope="col">{t('PLATFORM_OBSERVABILITY.TIMELINE.SUMMARY_COL_ISSUES')}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id}>
            <th scope="row">
              {row.id === PLATFORM_ROW_ID
                ? t('PLATFORM_OBSERVABILITY.TIMELINE.PLATFORM_ROW')
                : domainLabel(t, row.id)}
            </th>
            <td>{formatBand(row.current)}</td>
            <td>
              {row.issues
                .map((issue) => `${issueTypeLabel(t, issue.type)}: ${issue.message}`)
                .join('; ')}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Exported for the domain detail panel, which reuses the same segment shape. */
export type { TimelineSegment };
