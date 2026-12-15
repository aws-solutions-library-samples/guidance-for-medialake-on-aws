/**
 * The `timeline` component's RELATIONSHIP source — a relationship's edges over time
 *.
 *
 * One lane per counterpart (its label is the counterpart, linked through the same
 * `CounterpartLink` every relationship row uses), one bar per edge spanning `startDate →
 * endDate`, a marker for a one-date edge and a hollow marker for an undated one. The
 * algebra is `relationshipTimelineModel.ts`; colour and label come from the shared
 * category model, so a scope is one colour here and on the map.
 *
 * ## Rows come from the shared hook
 *
 * `useRelationshipSection` — the same direction derivation, the same hold while the
 * catalog decides it, the same section route. One page: the profile's `pageSize`
 * (default 25, max 100), with "showing N of M" when the relationship is longer.
 *
 * ## The brush
 *
 * On the link bus a bar or a marker is a BUTTON: pressing it publishes that period as
 * the group's brush, so a linked map dims the pins and a linked list fades the cards
 * whose edges fall wholly outside it; the clear control (and pressing the same bar
 * again) resets it. Hover and focus publish the counterpart, so a bar raises its pin.
 * OFF the bus (`linking: false`, or nothing linked yet) a bar is an `img` with the same
 * accessible name — a press that could move nothing is not offered as one.
 *
 * ## No dates at all
 *
 * A section whose edges carry no date has nothing for a date scale to say about them,
 * so it collapses to the existing marker strip over each link's `createdAt` with an
 * authoring hint (`TIMELINE_NO_EDGE_DATES`) — the honest form of "these links are not
 * dated yet", rather than a lane of identical hollow markers.
 */

import { clsx } from 'clsx';
import { X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Skeleton } from '@/shared/components/ui/primitives';
import type { ViewComponentProps } from '../componentContract';
import { edgeDateText } from '../edgeDates';
import { useSectionLink } from '../linking/LinkBusContext';
import { sectionLinkKey } from '../linking/linkBus';
import {
  CATEGORY_BAR_CLASS,
  CATEGORY_BORDER_CLASS,
  brushOfPeriod,
  categoryFieldOf,
  edgeValueLabel,
  periodOutsideBrush,
  type LinkBrush,
} from '../linking/linkedRows';
import { CounterpartLink } from '../relationships/RelationshipChrome';
import { relationshipProfileOf } from '../relationships/relationshipSectionModel';
import { useRelationshipSection } from '../relationships/useRelationshipSection';
import { sectionSkeletonItemsHeight } from '../sectionSkeletons';
import { SectionErrorState } from '../ViewSection';
import { SupportEmptyBlock } from './SupportChrome';
import { TimelineStrip } from './TimelineStrip';
import { relatedPageSizeOf } from './mapModel';
import {
  createdAtMarkersOf,
  relationshipTimelineOf,
  type LaneItem,
} from './relationshipTimelineModel';

function sameBrush(a: LinkBrush | null, b: LinkBrush | null): boolean {
  return a !== null && b !== null && a.start === b.start && a.end === b.end;
}

export function RelationshipTimeline({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const profile = relationshipProfileOf(section);
  const state = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize: relatedPageSizeOf(profile),
  });
  const link = useSectionLink(
    sectionLinkKey(section, profile?.relationshipType, state.direction, state.isDirectionDecided)
  );
  const linked = link.key !== null;

  // Held until the direction is a decision, then until the read answers — a pending
  // relationship is never drawn as "nothing linked".
  if (!state.isDirectionDecided || state.isPending) {
    return (
      <div data-testid={`timeline-related-pending-${section.id}`}>
        <Skeleton variant="rectangular" height={`${sectionSkeletonItemsHeight(section)}px`} />
      </div>
    );
  }
  if (state.isError) return <SectionErrorState onRetry={state.refetch} />;
  if (state.isEmpty) {
    return (
      <SupportEmptyBlock
        testId={`timeline-related-empty-${section.id}`}
        title={t('VIEW_RENDERER.TIMELINE_RELATED_EMPTY')}
        description={t('VIEW_RENDERER.TIMELINE_RELATED_EMPTY_DESC')}
      />
    );
  }

  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const categoryField = categoryFieldOf(profile, state.rows);
  const model = relationshipTimelineOf(state.rows, profile, categoryField, untitled);
  const footer = state.footer.show ? (
    <p data-testid={`timeline-showing-${section.id}`} className="text-micro-1 text-ev-micro-muted">
      {t('VIEW_RENDERER.TIMELINE_SHOWING', { shown: state.rows.length, total: state.total })}
    </p>
  ) : null;

  if (!model.dated) {
    // The FALLBACK — see the module doc.
    return (
      <div className="space-y-2" data-testid={`timeline-undated-links-${section.id}`}>
        <TimelineStrip
          sectionId={section.id}
          markers={createdAtMarkersOf(state.rows, untitled)}
          label={t('VIEW_RENDERER.TIMELINE_LINKS_CREATED_LABEL')}
          testIdPrefix="timeline-linked"
        />
        <p
          data-testid={`timeline-no-edge-dates-${section.id}`}
          className="text-micro-1 text-ev-micro-muted"
        >
          <span className="font-bold">{t('VIEW_RENDERER.TIMELINE_NO_EDGE_DATES')}</span>{' '}
          {t('VIEW_RENDERER.TIMELINE_NO_EDGE_DATES_DESC')}
        </p>
        {footer}
      </div>
    );
  }

  const categoryLabel = (item: LaneItem) =>
    item.category !== null && categoryField !== null
      ? edgeValueLabel(t, categoryField, item.category)
      : null;

  const itemName = (item: LaneItem, title: string) => {
    const category = categoryLabel(item);
    const start = edgeDateText(item.period.startIso);
    const end = edgeDateText(item.period.endIso);
    if (item.kind === 'bar') {
      return category === null
        ? t('VIEW_RENDERER.TIMELINE_BAR_LABEL', { title, start, end })
        : t('VIEW_RENDERER.TIMELINE_BAR_LABEL_CATEGORY', { title, category, start, end });
    }
    if (item.kind === 'marker') {
      const date = start || end;
      return category === null
        ? t('VIEW_RENDERER.TIMELINE_POINT_LABEL', { title, date })
        : t('VIEW_RENDERER.TIMELINE_POINT_LABEL_CATEGORY', { title, category, date });
    }
    return t('VIEW_RENDERER.TIMELINE_UNDATED_LABEL', { title });
  };

  const toggleBrush = (item: LaneItem) => {
    const next = brushOfPeriod(item.period);
    link.publishBrush(sameBrush(next, link.brush) ? null : next);
  };

  return (
    <div className="space-y-2" data-testid={`timeline-lanes-${section.id}`}>
      {link.brush !== null ? (
        <div
          data-testid={`timeline-brush-${section.id}`}
          className="flex items-center gap-1.5 text-micro-1 text-text-secondary"
        >
          <span>
            {t('VIEW_RENDERER.TIMELINE_BRUSH_ACTIVE', {
              start: edgeDateText(new Date(link.brush.start).toISOString().slice(0, 10)),
              end: edgeDateText(new Date(link.brush.end).toISOString().slice(0, 10)),
            })}
          </span>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => link.publishBrush(null)}
            aria-label={t('VIEW_RENDERER.LINK_BRUSH_CLEAR')}
            data-testid={`timeline-brush-clear-${section.id}`}
            className="h-5 min-w-0 px-1"
          >
            <X aria-hidden="true" className="size-3" />
          </Button>
        </div>
      ) : null}

      {/* The axis: year ticks over the same geometry the lanes use. */}
      <div className="flex gap-3" aria-hidden="true">
        <div className="w-24 shrink-0 @min-[640px]:w-40" />
        <div className="relative h-4 flex-1" data-testid={`timeline-axis-${section.id}`}>
          {model.ticks.map((tick) => (
            <span
              key={tick.year}
              data-testid={`timeline-tick-${section.id}-${tick.year}`}
              className="absolute -translate-x-1/2 font-mono text-micro-2 text-ev-micro-muted"
              style={{ left: `${tick.position}%` }}
            >
              {tick.year}
            </span>
          ))}
        </div>
      </div>

      <ul
        role="list"
        aria-label={t('VIEW_RENDERER.TIMELINE_LANES_LABEL')}
        data-testid={`timeline-lane-list-${section.id}`}
        data-lane-count={model.lanes.length}
        className="list-none space-y-1.5"
      >
        {model.lanes.map((lane) => (
          <li
            key={lane.counterpartId}
            data-testid={`timeline-lane-${section.id}-${lane.counterpartId}`}
            data-highlighted={link.hover === lane.counterpartId ? 'true' : 'false'}
            className="flex items-center gap-3"
            onMouseEnter={() => link.publishHover(lane.counterpartId)}
            onMouseLeave={() => link.publishHover(null)}
            onFocus={() => link.publishHover(lane.counterpartId)}
            onBlur={() => link.publishHover(null)}
          >
            <CounterpartLink
              entityId={entityId}
              row={lane.row}
              via="timeline-lane"
              testId={`timeline-lane-link-${section.id}-${lane.counterpartId}`}
              className={clsx(
                'w-24 shrink-0 truncate text-[12px] font-semibold text-text hover:underline @min-[640px]:w-40',
                link.hover === lane.counterpartId && 'underline'
              )}
            >
              {lane.title}
            </CounterpartLink>
            {/*
              The track sits on the MARKER GROUND, because that is the ground the category
              ramp is contrast-clamped against (3:1) — a bar border on the glass would carry
              no guarantee at all.
            */}
            <div className="relative h-7 flex-1 rounded-md bg-ev-marker-ground">
              {lane.items.map((item) => {
                const name = itemName(item, lane.title);
                const outside = link.brush !== null && periodOutsideBrush(item.period, link.brush);
                const selected = sameBrush(brushOfPeriod(item.period), link.brush);
                const tone =
                  item.kind === 'bar'
                    ? item.slot !== null
                      ? CATEGORY_BAR_CLASS[item.slot]
                      : 'border-ev-pin-ring bg-ev-pin-ring/15'
                    : item.slot !== null
                      ? CATEGORY_BORDER_CLASS[item.slot]
                      : 'border-ev-pin-ring';
                const common = {
                  'data-testid': `timeline-${item.kind}-${section.id}-${item.key}`,
                  'data-kind': item.kind,
                  'data-category': item.category ?? undefined,
                  'data-outside-brush': outside ? 'true' : 'false',
                  style:
                    item.kind === 'bar'
                      ? { left: `${item.left}%`, width: `${item.width}%` }
                      : { left: `${item.left}%` },
                };
                const shape = clsx(
                  'absolute top-1/2 -translate-y-1/2 border',
                  'transition-[transform,opacity] duration-150 motion-reduce:transition-none',
                  item.kind === 'bar'
                    ? 'flex h-5 items-center overflow-hidden rounded-md px-1.5 text-left text-[10px] font-semibold text-text'
                    : 'size-3 -translate-x-1/2 rounded-full border-2',
                  item.kind === 'undated'
                    ? 'border-dashed border-ev-pin-ring bg-transparent'
                    : tone,
                  item.kind === 'marker' && 'bg-ev-marker-ground',
                  outside && 'opacity-40',
                  selected && 'ring-2 ring-ev-selection'
                );
                const label =
                  item.kind === 'bar' ? (
                    <span className="truncate">{categoryLabel(item) ?? ''}</span>
                  ) : null;
                // An undated link has no period to brush: never a button, always a tooltip.
                if (item.kind === 'undated') {
                  return (
                    <span
                      key={item.key}
                      role="img"
                      aria-label={name}
                      title={t('VIEW_RENDERER.TIMELINE_UNDATED')}
                      className={shape}
                      {...common}
                    />
                  );
                }
                return linked ? (
                  <button
                    key={item.key}
                    type="button"
                    aria-label={name}
                    aria-pressed={selected}
                    title={name}
                    onClick={() => toggleBrush(item)}
                    className={clsx(shape, 'cursor-pointer hover:scale-105')}
                    {...common}
                  >
                    {label}
                  </button>
                ) : (
                  <span
                    key={item.key}
                    role="img"
                    aria-label={name}
                    title={name}
                    className={shape}
                    {...common}
                  >
                    {label}
                  </span>
                );
              })}
            </div>
          </li>
        ))}
      </ul>
      {footer}
    </div>
  );
}
