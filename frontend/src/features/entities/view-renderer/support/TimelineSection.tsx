/**
 * `timeline` — a DATE SCALE with two data sources, either or both (narrative-location
 * (see the module doc): the page entity's own date fields, and a relationship's edges.
 *
 * - **Own fields** (`bindings.fields`) — a scale of informational markers (DESIGN's
 *   Episode scene strip), drawn below as {@link OwnDateTimeline}.
 * - **A relationship** (`relationshipProfile`) — one lane per counterpart, one bar per
 *   edge (`RelationshipTimeline`). The server's `COMPONENT_CONTRACTS` marks the timeline
 *   `consumes_relationship_profile`, so a profile here is a source, not inert config.
 *
 * With neither, the section is the honest AUTHORING gap; with both, the own-date strip
 * renders above the lanes. A thin key component: `supportSectionModel.ts` owns the
 * own-date algebra, `relationshipTimelineModel.ts` the lane algebra, `TimelineStrip.tsx`
 * the strip anatomy, `SupportChrome.tsx` the dashed blocks.
 *
 * ## Every own-date marker is INFORMATIONAL, and that is not a shortcut
 *
 * The AC asks for markers that "deep-link to asset detail at the timecode where a
 * viewable asset exists (else informational)". The timecode half is structurally
 * unreachable on an entity page and the deep-link half has no target — four verified
 * blockers, written out in `supportSectionModel.ts`'s module doc — so the "else
 * informational" branch is the only one that exists. A marker is a `<span>`, never an
 * `<a>`, and it does not link to the page you are already on.
 *
 * ## `renderer: 'timeline'` on a `relationship-list` section is a DIFFERENT path
 *
 * That value is legal in the contract and already shipped: `rendererOf` degrades it to a
 * list with one logged warning. This component is the `component: 'timeline'` KEY.
 *
 * ## Requests
 *
 * The own-date half reads the page entity, which is already a page-open read, and
 * issues nothing of its own — `__tests__/supportSections.test.tsx` pins the whole request
 * list for a fields-only timeline. The relationship half is a section-wave read through
 * the shared relationship hook, and exists only when a profile is authored.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import { Skeleton } from '@/shared/components/ui/primitives';
import type { ViewComponentProps } from '../componentContract';
import { relationshipProfileOf } from '../relationships/relationshipSectionModel';
import { sectionSkeletonItemsHeight } from '../sectionSkeletons';
import { RelationshipTimeline } from './RelationshipTimeline';
import { SupportEmptyBlock, SupportGapBlock } from './SupportChrome';
import { TimelineStrip } from './TimelineStrip';
import { boundFieldNames, timelineMarkers } from './supportSectionModel';

export function TimelineSection(props: ViewComponentProps) {
  const { t } = useI18n('entities');
  const { section } = props;
  const hasFields = boundFieldNames(section).length > 0;
  const hasProfile = relationshipProfileOf(section) !== null;

  // Neither source — the honest AUTHORING gap: there is nothing to resolve and nothing
  // to say beyond "bind some dates, or a relationship whose links carry dates".
  if (!hasFields && !hasProfile) {
    return (
      <SupportGapBlock
        testId={`timeline-unbound-${section.id}`}
        title={t('VIEW_RENDERER.TIMELINE_UNBOUND')}
        description={t('VIEW_RENDERER.TIMELINE_UNBOUND_DESC')}
      />
    );
  }
  if (!hasProfile) return <OwnDateTimeline {...props} />;
  if (!hasFields) return <RelationshipTimeline {...props} />;
  return (
    <div className="space-y-4">
      <OwnDateTimeline {...props} />
      <RelationshipTimeline {...props} />
    </div>
  );
}

/** The page entity's own date fields as a marker strip (the pre-relationship timeline). */
function OwnDateTimeline({ section, entity }: ViewComponentProps) {
  const { t } = useI18n('entities');

  /*
    BRANCH ORDER IS LOAD-BEARING, and resolution comes LAST.

    `timelineMarkers` both resolves and REPORTS: when a bound field produces no marker
    it logs, once per section. Calling it before the entity lands logged "these bindings
    resolved to nothing a date scale can place" for EVERY bound field on every cold page
    open — the entity read runs in parallel with resolution by design — and the
    module-level dedupe then suppressed the accurate report that came after. Nothing may
    be CLAIMED, or REPORTED, about an unanswered read.
  */

  /*
    The entity has not landed — NOT an empty state. `sectionSkeletonItemsHeight`, not
    `sectionSkeletonHeight`: a mounted component's own placeholder
    must not re-reserve a chrome addend it is already drawing.
  */
  if (entity === undefined) {
    return (
      <div data-testid={`timeline-pending-${section.id}`}>
        <Skeleton variant="rectangular" height={`${sectionSkeletonItemsHeight(section)}px`} />
      </div>
    );
  }

  // Only now: the entity has landed, so a drop is a fact about the DATA.
  const scale = timelineMarkers(section, entity, humanizeFieldName);

  // Bound, settled, and nothing a date scale can place. Distinct from the gap: the author
  // did their part and the data has not.
  if (scale.markers.length === 0) {
    return (
      <SupportEmptyBlock
        testId={`timeline-empty-${section.id}`}
        title={t('VIEW_RENDERER.TIMELINE_EMPTY')}
        description={t('VIEW_RENDERER.TIMELINE_EMPTY_DESC')}
      />
    );
  }

  return (
    <div className="space-y-2">
      <TimelineStrip
        sectionId={section.id}
        markers={scale.markers}
        label={t('VIEW_RENDERER.TIMELINE_SCALE_LABEL')}
      />
      {scale.dropped.length > 0 ? (
        // The AC's "malformed values omit per row", said out loud. One line, whatever the
        // count — the detail is in the logged warning.
        <p
          data-testid={`timeline-dropped-${section.id}`}
          data-dropped-count={scale.dropped.length}
          className={clsx('text-micro-1 text-ev-micro-muted')}
        >
          {t('VIEW_RENDERER.TIMELINE_DROPPED', { count: scale.dropped.length })}
        </p>
      ) : null}
    </div>
  );
}
