/**
 * MarkerTimeline — the asset's marker lanes as a labelled timeline BELOW the player.
 *
 * The lanes used to be drawn as overlay bars on the video's own control area: thin
 * rows over the picture, with nowhere to name them. With a dozen lanes (three methods
 * of stories, interviews and speakers side by side) nobody could tell which row was
 * which, and the rows covered the lower third of the programme. Here every lane gets:
 *
 * - a fixed LABEL column (colour, name, count, 👁) that never overlaps a marker;
 * - its own row, grouped (audio, editorial, ...) under a collapsible header with the
 *   group 👁, plus a 👁 for every lane at once;
 * - one playhead running through every row, and click-to-seek anywhere on a track.
 *
 * Visibility is the SAME store the Segment Metadata tab writes (`hiddenLanes`,
 * `candidateLanes`), so the two surfaces cannot disagree. A hidden lane keeps its
 * row dimmed while its already-preloaded data stays out of the rendered track.
 */

import { memo, useMemo, useState, type CSSProperties } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, ChevronRight, Eye, EyeOff, Rows2, Rows4 } from 'lucide-react';

import { useI18n } from '@/i18n';
import { resolveEntityMarkerColor, resolveMarkerColor } from '@/config/marker-colors';
import { useMarkerPalette } from '@/shared/player/useMarkerPalette';
import { ToggleButton } from '@/shared/components/ui/primitives';

import {
  segmentsFromPages,
  useMarkerBars as useMarkerBarsQuery,
  useNamespaceSegments,
} from '../../../api/segments';
import { FACE_LABELS_MAX_PERSONS, useFaceLabels } from '@/features/entities';
import {
  APPEARANCES_NAMESPACE,
  appearanceLabel,
  humanizeFieldKey,
  itemEntityKey,
  laneDisplayLabel,
} from '../../panels/segment-metadata/segment-model';
import {
  formatTimecode,
  readStored,
  rulerTicks,
  timelineGroups,
  writeStored,
  type TimelineDensity,
  type TimelineRow,
} from './markerTimelineModel';
import {
  useAssetDetailActions,
  useCandidateLanes,
  useHiddenLanes,
  useSelectedMarker,
} from '../../../store/assetDetailStore';
import {
  useDetailPlayerCurrentTime,
  useDetailPlayerDuration,
} from '../../../store/detailPlayerTimeStore';
import { useSegmentEditorGuard } from '../../../context/SegmentEditorGuardContext';
import { storyBandColor } from '../../../hooks/storyBand';
import { useAssetTimeFormat } from '../../../hooks/useAssetTimeFormat';

/** Width of the label column. One value, so the playhead can be placed from it. */
const LABEL_WIDTH_PX = 216;

export interface MarkerTimelineProps {
  assetId: string;
  onSeek?: (seconds: number) => void;
}

/** Row and track heights per density, in Tailwind classes. */
const ROW = {
  normal: { row: 'h-5', track: 'h-3', text: 'text-[11px]' },
  compact: { row: 'h-3', track: 'h-2', text: 'text-[9px]' },
} as const;

export const MarkerTimeline = memo(function MarkerTimeline({
  assetId,
  onSeek,
}: MarkerTimelineProps) {
  const { t } = useI18n(['assets']);
  const { data: bars = [] } = useMarkerBarsQuery(assetId);
  const hiddenLanes = useHiddenLanes();
  const candidateLanes = useCandidateLanes();
  const { setLanesHidden } = useAssetDetailActions();
  const durationMs = useDetailPlayerDuration() * 1000;

  // Remembered across assets and sessions: how a user likes the drawer is a preference,
  // not a property of one asset.
  const [open, setOpenState] = useState(() => readStored('open', true));
  const [density, setDensityState] = useState<TimelineDensity>(() =>
    readStored<TimelineDensity>('density', 'normal') === 'compact' ? 'compact' : 'normal'
  );
  const [closedGroups, setClosedGroupsState] = useState<Record<string, boolean>>(() =>
    readStored('closedGroups', {})
  );
  const setOpen = (next: boolean) => {
    setOpenState(next);
    writeStored('open', next);
  };
  const setDensity = (next: TimelineDensity) => {
    setDensityState(next);
    writeStored('density', next);
  };
  const setClosedGroups = (next: Record<string, boolean>) => {
    setClosedGroupsState(next);
    writeStored('closedGroups', next);
  };

  const groups = useMemo(
    () => timelineGroups(bars, hiddenLanes, candidateLanes),
    [bars, hiddenLanes, candidateLanes]
  );
  if (groups.length === 0) return null;

  const namespacesOf = (rows: TimelineRow[]) => [...new Set(rows.map((r) => r.bar.visibilityKey))];
  const allKeys = namespacesOf(groups.flatMap((g) => g.rows));
  const allHidden = (keys: string[]) =>
    keys.length > 0 && keys.every((k) => hiddenLanes.includes(k));
  const laneCount = groups.reduce(
    (n, g) => n + g.rows.filter((r) => r.bar.alias === 'production').length,
    0
  );

  return (
    <section
      className="flex min-h-0 flex-col rounded-xl border border-border bg-surface text-[11px]"
      aria-label={t('DETAIL.SHELL.SEGMENTS.TIMELINE_LABEL')}
      data-testid="marker-timeline"
      style={{ '--timeline-label-w': `${LABEL_WIDTH_PX}px` } as CSSProperties}
    >
      <div className="flex items-center gap-2 px-2 py-1">
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          className="flex min-w-0 flex-1 items-center gap-1 text-left font-semibold text-text-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
          data-testid="marker-timeline-toggle"
        >
          {open ? (
            <ChevronDown size={13} aria-hidden="true" />
          ) : (
            <ChevronRight size={13} aria-hidden="true" />
          )}
          {t('DETAIL.SHELL.SEGMENTS.TIMELINE_TITLE', { count: laneCount })}
        </button>
        <ToggleButton
          isSelected={density === 'compact'}
          onChange={() => setDensity(density === 'compact' ? 'normal' : 'compact')}
          size="sm"
          aria-label={t('DETAIL.SHELL.SEGMENTS.TIMELINE_COMPACT')}
          className="h-5 min-w-0 flex-shrink-0 border-0 bg-transparent px-1 text-text-tertiary hover:text-text"
          data-testid="timeline-density"
        >
          {density === 'compact' ? (
            <Rows4 size={12} aria-hidden="true" />
          ) : (
            <Rows2 size={12} aria-hidden="true" />
          )}
        </ToggleButton>
        <LaneEye
          hidden={allHidden(allKeys)}
          onChange={(hide) => setLanesHidden(allKeys, hide)}
          label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_ALL_LANES')}
          testId="timeline-eye-all"
        />
      </div>

      {open ? (
        <div className="min-h-0 overflow-y-auto pb-1" data-testid="marker-timeline-rows">
          <div className="relative">
            <Ruler assetId={assetId} durationMs={durationMs} onSeek={onSeek} />
            {groups.map((group) => {
              const keys = namespacesOf(group.rows);
              const closed = closedGroups[group.group] ?? false;
              return (
                <div key={group.group} role="group" aria-label={humanizeFieldKey(group.group)}>
                  <div className="flex items-center gap-1 px-2 pt-1 text-[10px] font-extrabold uppercase tracking-widest text-text-tertiary">
                    <button
                      type="button"
                      onClick={() => setClosedGroups({ ...closedGroups, [group.group]: !closed })}
                      aria-expanded={!closed}
                      className="flex min-w-0 flex-1 items-center gap-1 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
                      data-testid={`timeline-group-${group.group}`}
                    >
                      {closed ? (
                        <ChevronRight size={11} aria-hidden="true" />
                      ) : (
                        <ChevronDown size={11} aria-hidden="true" />
                      )}
                      <span className="truncate">{humanizeFieldKey(group.group)}</span>
                      {closed ? (
                        <span className="font-normal normal-case tracking-normal">
                          {t('DETAIL.SHELL.SEGMENTS.TIMELINE_GROUP_CLOSED', { count: keys.length })}
                        </span>
                      ) : null}
                    </button>
                    <LaneEye
                      hidden={allHidden(keys)}
                      onChange={(hide) => setLanesHidden(keys, hide)}
                      label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_GROUP', {
                        group: humanizeFieldKey(group.group),
                      })}
                      testId={`timeline-eye-group-${group.group}`}
                    />
                  </div>
                  {closed
                    ? null
                    : group.rows.map((row) => (
                        <TimelineLane
                          key={row.bar.id}
                          assetId={assetId}
                          row={row}
                          durationMs={durationMs}
                          onSeek={onSeek}
                          density={density}
                        />
                      ))}
                </div>
              );
            })}
            <Playhead durationMs={durationMs} />
          </div>
        </div>
      ) : null}
    </section>
  );
});

/** The bulk / per-lane 👁. "Hidden" shows only when every key it covers is hidden. */
function LaneEye({
  hidden,
  onChange,
  label,
  testId,
}: {
  hidden: boolean;
  onChange: (hide: boolean) => void;
  label: string;
  testId: string;
}) {
  return (
    <ToggleButton
      isSelected={!hidden}
      onChange={() => onChange(!hidden)}
      size="sm"
      aria-label={label}
      className="h-5 min-w-0 flex-shrink-0 border-0 bg-transparent px-1 text-text-tertiary hover:text-text"
      data-testid={testId}
    >
      {hidden ? <EyeOff size={12} aria-hidden="true" /> : <Eye size={12} aria-hidden="true" />}
    </ToggleButton>
  );
}

/** One lane: label column + track. Fetches its rows only while visible. */
const TimelineLane = memo(function TimelineLane({
  assetId,
  row,
  durationMs,
  onSeek,
  density,
}: {
  assetId: string;
  row: TimelineRow;
  durationMs: number;
  onSeek?: (seconds: number) => void;
  density: TimelineDensity;
}) {
  const size = ROW[density];
  const { t } = useI18n(['assets']);
  const { bar, visible } = row;
  const palette = useMarkerPalette();
  const { toggleLane, toggleMarkerSelection } = useAssetDetailActions();
  const { requestTransition } = useSegmentEditorGuard();
  const selected = useSelectedMarker(assetId);
  const formatTime = useAssetTimeFormat(assetId, formatTimecode);
  const query = useNamespaceSegments(assetId, bar.namespace, bar.alias, { enabled: visible });
  // Keep the track empty until the shared infinite query reaches its terminal page.
  // Rendering an in-flight prefix would make marker positions/counts describe a
  // partial timeline even though the page-level preloader is still following cursors.
  const items = visible && query.hasNextPage === false ? segmentsFromPages(query.data) : [];
  // Who is on screen is named in the user's language ("Visage 7"), from the same face
  // labels read the Segments tab uses, never from the row's stored English label.
  const appearancesLane = bar.namespace === APPEARANCES_NAMESPACE;
  const facePersonIds = appearancesLane
    ? [
        ...new Set(
          items
            .map((item) => item.payload?.personId)
            .filter((id): id is string => typeof id === 'string' && id.trim() !== '')
        ),
      ]
        .sort()
        .slice(0, FACE_LABELS_MAX_PERSONS)
    : [];
  const { data: faceLabelsData } = useFaceLabels(assetId, facePersonIds, {
    enabled: appearancesLane && items.length > 0,
  });

  const color = resolveMarkerColor(
    { colorToken: bar.colorToken, colorHue: bar.colorHue, colorOverride: bar.colorOverride },
    palette
  );
  const candidate = bar.alias === 'candidate';
  const laneName = laneDisplayLabel(bar.namespace, bar.label);
  const label = candidate
    ? t('DETAIL.SHELL.SEGMENTS.TIMELINE_CANDIDATE', { lane: laneName })
    : laneName;
  const span = durationMs > 0 ? durationMs : Math.max(1, ...items.map((i) => i.endMs || i.startMs));

  return (
    <div
      className={clsx('flex items-center', size.row, size.text, !visible && 'opacity-50')}
      data-testid={`timeline-lane-${bar.id}`}
    >
      <div
        className="flex h-full flex-shrink-0 items-center gap-1.5 px-2"
        style={{ width: LABEL_WIDTH_PX }}
      >
        <span
          className={clsx(
            'h-2 w-2 flex-shrink-0 rounded-full',
            candidate && 'ring-1 ring-offset-0'
          )}
          style={{ backgroundColor: color }}
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1 truncate text-text" title={`${label} (${bar.namespace})`}>
          {label}
        </span>
        {query.isFetchNextPageError ? (
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              void query.fetchNextPage();
            }}
            className="flex-shrink-0 rounded-sm text-[9px] font-semibold text-danger underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            aria-label={`${t('DETAIL.SHELL.SEGMENTS.LOAD_FAILED')} ${t('DETAIL.SHELL.SEGMENTS.RETRY')}`}
          >
            {t('DETAIL.SHELL.SEGMENTS.RETRY')}
          </button>
        ) : (
          <span className="flex-shrink-0 font-mono text-[10px] text-text-tertiary">
            {bar.markerCount}
          </span>
        )}
        {candidate ? null : (
          <LaneEye
            hidden={!visible}
            onChange={() => toggleLane(bar.visibilityKey)}
            label={t('DETAIL.SHELL.SEGMENTS.TOGGLE_LANE', { lane: laneName })}
            testId={`timeline-eye-${bar.visibilityKey}`}
          />
        )}
      </div>
      <div
        className={clsx(
          'relative mr-2 min-w-0 flex-1 cursor-pointer rounded-sm bg-surface-variant/60',
          size.track
        )}
        onClick={(event) => {
          if (!onSeek || span <= 0) return;
          const rect = event.currentTarget.getBoundingClientRect();
          const fraction = (event.clientX - rect.left) / Math.max(1, rect.width);
          onSeek((Math.min(1, Math.max(0, fraction)) * span) / 1000);
        }}
        data-testid={`timeline-track-${bar.id}`}
      >
        {items.map((item) => {
          const start = Math.max(0, item.startMs);
          const end = Number.isFinite(item.endMs) && item.endMs > start ? item.endMs : start;
          const isSelected = selected?.barId === bar.id && selected?.segmentId === item.id;
          const entityKey = bar.colorBy ? itemEntityKey(item, bar.colorBy) : null;
          // A story band is the story colour at reduced alpha (same helper as the overlay).
          const fill = entityKey
            ? (storyBandColor(
                bar.namespace,
                item,
                resolveEntityMarkerColor(
                  { colorToken: bar.colorToken, colorOverride: bar.colorOverride },
                  palette,
                  entityKey
                )
              ) ?? color)
            : color;
          const text = appearancesLane
            ? (appearanceLabel(item, faceLabelsData ?? null, (number) =>
                t('DETAIL.SHELL.SEGMENTS.FACE_UNNAMED', { number })
              ).name ?? '')
            : typeof item.payload?.label === 'string'
              ? item.payload.label
              : '';
          const name = `${label} · ${formatTime(start)}–${formatTime(end)}${text ? ` · ${text}` : ''}`;
          return (
            <button
              key={item.id}
              type="button"
              title={name}
              aria-label={name}
              aria-pressed={isSelected}
              className={clsx(
                // The right edge in the surface colour keeps back-to-back segments (a
                // partitioned lane like stories) reading as separate markers.
                'absolute top-0 h-full rounded-[2px] border-r border-surface focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                candidate && 'opacity-60',
                isSelected && 'ring-2 ring-text'
              )}
              style={{
                left: `${(start / span) * 100}%`,
                width: `max(2px, ${((end - start) / span) * 100}%)`,
                backgroundColor: fill,
              }}
              onClick={(event) => {
                event.stopPropagation();
                void requestTransition(() => {
                  onSeek?.(start / 1000);
                  toggleMarkerSelection({
                    assetId,
                    barId: bar.id,
                    segmentId: item.id,
                    startMs: start,
                    origin: 'timeline',
                  });
                });
              }}
              data-testid={`timeline-marker-${item.id}`}
            />
          );
        })}
      </div>
    </div>
  );
});

/**
 * The time ruler above the tracks — the timeline's own reference, so every lane lines
 * up with it whatever the player's chroming looks like. Click or drag to seek. Sticky,
 * so it stays in view while the lanes scroll under it.
 */
function Ruler({
  assetId,
  durationMs,
  onSeek,
}: {
  assetId: string;
  durationMs: number;
  onSeek?: (seconds: number) => void;
}) {
  const { t } = useI18n(['assets']);
  // Wall-clock time of day for a live source on a real clock; seeks stay in asset time.
  const formatTime = useAssetTimeFormat(assetId, formatTimecode);
  const currentMs = useDetailPlayerCurrentTime() * 1000;
  const [width, setWidth] = useState(0);
  const [dragging, setDragging] = useState(false);
  const ticks = rulerTicks(durationMs, width);

  const seekAt = (element: HTMLElement, clientX: number) => {
    if (!onSeek || durationMs <= 0) return;
    const rect = element.getBoundingClientRect();
    const fraction = Math.min(1, Math.max(0, (clientX - rect.left) / Math.max(1, rect.width)));
    onSeek((fraction * durationMs) / 1000);
  };

  return (
    <div
      className="sticky top-0 z-10 flex h-5 items-center bg-surface"
      data-testid="timeline-ruler"
    >
      <div
        className="flex-shrink-0 px-2 text-[9px] uppercase tracking-wide text-text-tertiary"
        style={{ width: LABEL_WIDTH_PX }}
      >
        {formatTime(currentMs)}
      </div>
      <div
        ref={(element) => {
          if (element && element.clientWidth !== width) setWidth(element.clientWidth);
        }}
        role="slider"
        tabIndex={0}
        aria-label={t('DETAIL.SHELL.SEGMENTS.TIMELINE_RULER')}
        aria-valuemin={0}
        aria-valuemax={Math.round(durationMs / 1000)}
        aria-valuenow={Math.round(currentMs / 1000)}
        aria-valuetext={formatTime(currentMs)}
        className={clsx(
          'relative mr-2 h-full min-w-0 flex-1 select-none border-b border-border',
          dragging ? 'cursor-grabbing' : 'cursor-pointer'
        )}
        onPointerDown={(event) => {
          event.currentTarget.setPointerCapture?.(event.pointerId);
          setDragging(true);
          seekAt(event.currentTarget, event.clientX);
        }}
        onPointerMove={(event) => {
          if (dragging) seekAt(event.currentTarget, event.clientX);
        }}
        onPointerUp={() => setDragging(false)}
        onPointerCancel={() => setDragging(false)}
        onKeyDown={(event) => {
          if (!onSeek) return;
          const step = event.shiftKey ? 60 : 5;
          if (event.key === 'ArrowRight') onSeek(currentMs / 1000 + step);
          else if (event.key === 'ArrowLeft') onSeek(Math.max(0, currentMs / 1000 - step));
          else return;
          event.preventDefault();
        }}
        data-testid="timeline-ruler-track"
      >
        {ticks.map((tick) => (
          <span
            key={tick.ms}
            className="absolute bottom-0 h-full"
            style={{ left: `${tick.fraction * 100}%` }}
          >
            <span className="absolute bottom-0 h-1.5 w-px bg-border" aria-hidden="true" />
            <span className="absolute bottom-1.5 left-1 whitespace-nowrap font-mono text-[9px] text-text-tertiary">
              {formatTime(tick.ms)}
            </span>
          </span>
        ))}
      </div>
    </div>
  );
}

/** One playhead through every track, placed from the label column's width. */
function Playhead({ durationMs }: { durationMs: number }) {
  const currentMs = useDetailPlayerCurrentTime() * 1000;
  if (durationMs <= 0) return null;
  const pct = Math.min(1, Math.max(0, currentMs / durationMs));
  return (
    <div
      className="pointer-events-none absolute top-0 bottom-0 z-20 w-px bg-primary"
      style={{
        left: `calc(var(--timeline-label-w) + (100% - var(--timeline-label-w) - 0.5rem) * ${pct})`,
      }}
      aria-hidden="true"
      data-testid="marker-timeline-playhead"
    />
  );
}
