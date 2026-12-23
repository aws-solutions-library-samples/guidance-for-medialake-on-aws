/**
 * `segment-bar` — WHEN things happen, along one horizontal time bar.
 *
 * Reads a `relationshipProfile` like every relationship component (same hook, same
 * direction derivation, same paging and "View all ›" expand), and draws its rows as
 * segments: one TRACK per counterpart, each link a segment on that counterpart's track, all
 * on one shared scale that runs from the earliest start to the latest end among the loaded
 * rows. On an interview page the participants are the tracks and each segment is where that
 * person is on screen, which is the reason the component exists.
 *
 * ## Where a range comes from
 *
 * `bindings.startField` / `bindings.endField` (defaults `startTime` / `endTime`) name the
 * edge fields holding a link's range; `segmentBarModel` parses them as programme time. A row
 * whose range is unusable is LISTED under the bar ("Without a time range"), never dropped.
 *
 * ## What each part offers
 *
 * - the track label is a `CounterpartLink` to the counterpart, as everywhere else;
 * - a segment's accessible name is the counterpart plus its formatted range;
 * - a segment is a link that opens the programme hour at that range WHEN the page entity is
 *   a timed interview (the same `interviewSpanOf` + `interviewLinkSearch` the header's timing
 *   row uses), and a plain labelled mark otherwise — never a link that goes nowhere;
 * - a counterpart that is itself a timed interview keeps its existing `InterviewRangeLink`
 *   beside its track label.
 *
 * Not on the section link bus: a segment does not publish hover or read a brush, so the
 * component is not in `LINKABLE_COMPONENTS` and offers no `linking` toggle.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { formatTimecode } from '@/shared/utils/format';
import type { ViewComponentProps } from '../componentContract';
import { interviewLinkSearch, interviewSpanOf } from '../../model/interviewSpan';
import { SectionErrorState } from '../ViewSection';
import {
  counterpartTitle,
  counterpartTypeLabels,
  relationshipPreviewSize,
  relationshipSectionHeading,
} from './relationshipSectionModel';
import {
  CounterpartLink,
  RelationshipEmpty,
  RelationshipFooter,
  RelationshipPending,
  RelationshipUnbound,
  RelationshipUnpublished,
} from './RelationshipChrome';
import { InterviewRangeLink } from './InterviewRangeLink';
import { segmentBarOf, type Segment } from './segmentBarModel';
import { useRelationshipSection } from './useRelationshipSection';
import { useEntityIdentityResolver } from '../identity';
import { useRelationshipTypes } from '../../api';

const SEGMENT_CLASS =
  'absolute top-0 block h-full rounded-sm bg-[var(--ev-selection)] opacity-80 ' +
  'hover:opacity-100 focus-visible:outline-none focus-visible:ring-2 ' +
  'focus-visible:ring-[var(--color-primary)]';

export function SegmentBarSection({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const previewSize = relationshipPreviewSize(section, 'segments');
  const state = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize,
    reportEmpty: true,
  });
  const { data: relationshipTypes } = useRelationshipTypes();
  const resolveIdentity = useEntityIdentityResolver();

  if (state.profile === null) return <RelationshipUnbound sectionId={section.id} />;
  if (state.isUnpublished) {
    return (
      <RelationshipUnpublished
        sectionId={section.id}
        relationshipType={state.profile.relationshipType}
      />
    );
  }
  if (!state.isDirectionDecided || state.isPending) {
    return <RelationshipPending section={section} />;
  }
  if (state.isError) return <SectionErrorState onRetry={state.refetch} />;

  const label = relationshipSectionHeading(section, t, t('VIEW_RENDERER.UNTITLED_SECTION'));
  if (state.isEmpty) {
    return (
      <RelationshipEmpty
        sectionId={section.id}
        label={label}
        canLink={
          summary?.actions?.link === true && state.direction === 'outgoing' && !state.profile.via
        }
        counterpartTypes={counterpartTypeLabels(
          state.profile.relationshipType,
          state.direction,
          relationshipTypes,
          (slug) => resolveIdentity(slug).label,
          {
            pageTypeId: entity?.entityTypeId || summary?.entityType || null,
            declared: state.profile.counterpartTypes,
          }
        )}
      />
    );
  }

  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const model = segmentBarOf(state.rows, section);
  const span = entity ? interviewSpanOf(entity) : null;
  const playAsset = span && span.kind !== 'story' ? span.assetId : null;
  const rangeText = (segment: Segment) =>
    t('INTERVIEW_TIMING.RANGE', {
      start: formatTimecode(segment.startSeconds * 1000),
      end: formatTimecode(segment.endSeconds * 1000),
    });

  return (
    <div className="space-y-2" data-testid={`segment-bar-${section.id}`}>
      {model.min !== null && model.max !== null ? (
        <div className="space-y-1.5">
          <div
            className="flex justify-between font-mono text-micro-1 text-ev-micro-muted"
            aria-hidden="true"
            data-testid={`segment-bar-axis-${section.id}`}
          >
            <span>{formatTimecode(model.min * 1000)}</span>
            <span>{formatTimecode(model.max * 1000)}</span>
          </div>
          <ul className="space-y-1.5">
            {model.tracks.map((track) => {
              const name = counterpartTitle(track.row, untitled);
              return (
                <li
                  key={track.counterpartId || track.row.relationshipId}
                  data-testid={`segment-bar-track-${track.row.relationshipId}`}
                >
                  <div className="flex items-center gap-1">
                    <CounterpartLink
                      entityId={entityId}
                      row={track.row}
                      via="segment-bar"
                      testId={`segment-bar-label-${track.row.relationshipId}`}
                      className="min-w-0 truncate text-[12px] font-semibold text-text hover:underline"
                    >
                      {name}
                    </CounterpartLink>
                    <InterviewRangeLink row={track.row} />
                  </div>
                  <div
                    className="relative mt-0.5 h-3 rounded-sm bg-[var(--surface-bg-hover)]"
                    data-testid={`segment-bar-lane-${track.row.relationshipId}`}
                  >
                    {track.segments.map((segment) => {
                      const style = { left: `${segment.left}%`, width: `${segment.width}%` };
                      const accessibleName = t('VIEW_RENDERER.SEGMENT_BAR_SEGMENT', {
                        name,
                        range: rangeText(segment),
                      });
                      const testId = `segment-bar-segment-${segment.row.relationshipId}`;
                      return playAsset !== null ? (
                        <Link
                          key={segment.row.relationshipId}
                          to="/assets/$assetId"
                          params={{ assetId: playAsset }}
                          search={interviewLinkSearch(segment.startSeconds, segment.endSeconds, [
                            { startSeconds: segment.startSeconds, endSeconds: segment.endSeconds },
                          ])}
                          aria-label={accessibleName}
                          className={SEGMENT_CLASS}
                          style={style}
                          data-testid={testId}
                        />
                      ) : (
                        <span
                          key={segment.row.relationshipId}
                          role="img"
                          aria-label={accessibleName}
                          className={clsx(SEGMENT_CLASS, 'cursor-default')}
                          style={style}
                          data-testid={testId}
                        />
                      );
                    })}
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
      {model.unplaced.length > 0 ? (
        <div data-testid={`segment-bar-unplaced-${section.id}`}>
          <p className="text-micro-1 font-bold text-ev-micro-muted">
            {t('VIEW_RENDERER.SEGMENT_BAR_UNPLACED', { count: model.unplaced.length })}
          </p>
          <ul className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5">
            {model.unplaced.map((row) => (
              <li key={row.relationshipId}>
                <CounterpartLink
                  entityId={entityId}
                  row={row}
                  via="segment-bar"
                  testId={`segment-bar-unplaced-link-${row.relationshipId}`}
                  className="text-[12px] text-text-secondary hover:underline"
                >
                  {counterpartTitle(row, untitled)}
                </CounterpartLink>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <RelationshipFooter
        sectionId={section.id}
        footer={state.footer}
        expanded={state.expanded}
        onExpand={state.expand}
      />
    </div>
  );
}
