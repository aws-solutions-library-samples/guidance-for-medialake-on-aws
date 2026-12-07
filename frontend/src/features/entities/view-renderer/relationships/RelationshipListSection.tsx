/**
 * `relationship-list` — rows, 2:3 poster cards, or type-tinted chips; and a story's
 * `parts` (`StoryPartsList`) and `proposals` (`StoryProposalsSection`, two reads).
 *
 * One registry key, four renderer values, one component: `list` draws hairline
 * rows, `cards` and `map-linked-cards` draw a `SectionEntityCard` grid, and `chips`
 * draws a pill grid. Each is the same branch `sectionSkeletonSpec` takes (`cards` /
 * `map-linked-cards` → the 190px card row, `chips` → the 40px pill row, everything
 * else → the 44px list row), so the height reserved before mount and the shape that
 * arrives agree by construction.
 *
 * ## `chips` exists for counterparts that have no art
 *
 * A topic has no asset and no face, so a 2:3 poster card for it is a monogram in a
 * tall frame — the card grid told the reader nothing a label would not, at six times
 * the height. The chip is the type's identity treatment (`identitySurface`: tint,
 * ring, icon — the same vocabulary the header chip and the graph nodes use) around
 * the counterpart's title, with the first configured edge column as a trailing
 * detail. It is still a `CounterpartLink`, so it navigates like every other row.
 *
 * ## `map-linked-cards` renders cards, and nothing more, on purpose
 *
 * Its ⌖ pan affordance needs a map section to pan, and the map component is Story
 * 1.15. Rendering the cards now and leaving the affordance to the story that has
 * something to pan is the honest split; recorded as a residual rather than shipped
 * as a dead ⌖.
 *
 * ## The card is the SAME card the entities list draws
 *
 * `SectionEntityCard` — the one component every card-drawing section uses, which delegates
 * to `PresentationCard`, the entities list's own card, fed by an `EntityCardModel`
 * (`EntitySection` → `entityCardModel`). It used to be `CompactEntityCard` inside a
 * `CardConfigProvider`, which meant one person rendered as two visibly different cards
 * depending on whether you were looking at the list or at a detail page's section. The
 * model comes from `counterpartCardModel`, which projects the row's counterpart snapshot
 * and leaves the two fields that snapshot cannot carry (summary columns, verification)
 * honestly empty.
 *
 * No `CardConfigProvider`: `PresentationCard` takes its box and fit as PROPS precisely so
 * it can render without one (its own docstring says so), and the list renders it that way
 * too. The card stays inside `CounterpartLink`, so middle-click, copy-link and the
 * tombstone treatment are unchanged — `CardRoot` without `onPress` is a
 * `div role="article"`, so nothing interactive is nested inside the anchor.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { SectionEntityCard } from '../SectionEntityCard';
import { useCuedPosterResolver } from '../../model/cuedPoster';
import { readAnalysisStatus } from '../../model/analysisStatus';
import { AnalysisStatusBadge } from '../../components/AnalysisStatusBadge';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import type { ViewComponentProps } from '../componentContract';
import { sectionPrimaryCount } from '../groupCounts';
import { identitySurface, useEntityIdentityResolver } from '../identity';
import { sectionGridClass } from '../sectionSkeletons';
import { SectionErrorState } from '../ViewSection';
import {
  CounterpartLink,
  EdgeValue,
  RelationshipCount,
  RelationshipEmpty,
  RelationshipFooter,
  RelationshipPending,
  RelationshipUnbound,
} from './RelationshipChrome';
import {
  counterpartCardModel,
  counterpartTitle,
  counterpartTypeLabels,
  interviewCardContext,
  relationshipSectionHeading,
  edgeColumns,
  edgeValueOf,
  previewKindOfListRenderer,
  relationshipPreviewSize,
  rendererOf,
} from './relationshipSectionModel';
import { useRelationshipSection } from './useRelationshipSection';
import { InterviewRangeLink } from './InterviewRangeLink';
import { StoryPartsList } from './StoryPartsList';
import { StoryProposalsSection } from './StoryProposalsSection';
import { useRelationshipTypes } from '../../api';

export function RelationshipListSection(props: ViewComponentProps) {
  // `proposals` reads both directions, so it is its own component (two reads, no shared
  // hook order with the single-read body).
  if (rendererOf(props.section) === 'proposals') return <StoryProposalsSection {...props} />;
  return <RelationshipListBody {...props} />;
}

function RelationshipListBody({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const renderer = rendererOf(section);
  const previewSize = relationshipPreviewSize(section, previewKindOfListRenderer(renderer));
  const state = useRelationshipSection({ section, entityId, entity, summary, previewSize });
  // The same shared catalog read `useRelationshipSection` already issued — this is
  // its data, not a second request, and it is what makes the header count agree
  // with the direction the rows were fetched with.
  const { data: relationshipTypes } = useRelationshipTypes();
  const resolveIdentity = useEntityIdentityResolver();
  /*
    Card models built up front so the cued-poster read is per distinct ASSET for the whole
    section rather than per row, and so the card stays renderable without a QueryClient.
    An empty list on an unbound / pending section costs no read.
  */
  const cardModels = state.rows.map((row) => ({
    row,
    identity: resolveIdentity(row.counterpart.entityTypeId),
  }));
  // On an interview page a participant card plays the interview's asset and range, not the
  // person's own primary asset (which may be another recording entirely).
  const cardContext = interviewCardContext(
    state.profile?.relationshipType,
    state.direction,
    entity
  );
  const cuedPosterFor = useCuedPosterResolver(
    cardModels.map(({ row, identity }) => counterpartCardModel(row, identity, '', cardContext).art)
  );

  if (state.profile === null) return <RelationshipUnbound sectionId={section.id} />;

  // Held until the direction is a decision — see `useRelationshipSection`'s doc.
  if (!state.isDirectionDecided) return <RelationshipPending section={section} />;

  // A story relationship section ships without a label and reads its default heading.
  const label = relationshipSectionHeading(section, t, t('VIEW_RENDERER.UNTITLED_SECTION'));
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const columns = edgeColumns(state.profile, humanizeFieldName);

  // Summary-borne, so it is on screen while the rows are still in flight.
  const count = (
    <RelationshipCount
      sectionId={section.id}
      count={sectionPrimaryCount(section, summary, relationshipTypes)}
    />
  );

  if (state.isError) {
    return (
      <div className="space-y-2">
        {count}
        <SectionErrorState onRetry={state.refetch} />
      </div>
    );
  }

  // A story with no parts says so in its own words ("No parts yet"); the parts are the
  // pipeline's, so there is no link CTA to offer.
  const body =
    state.isEmpty && renderer !== 'parts' ? (
      <RelationshipEmpty
        sectionId={section.id}
        label={label}
        // Fail-closed on the capability: an absent `link` key means the affordance was
        // never evaluated, which is not the same as `false` and must not render a CTA.
        // ANDed with `outgoing`, because `LinkRelationshipDialog` makes the page entity
        // the source and filters to `sourceTypes.includes(pageType)` — the exact
        // negation of the condition that derived `incoming`, so on an incoming section
        // this section's own relationship type is not in the picker at all.
        canLink={summary?.actions?.link === true && state.direction === 'outgoing'}
        counterpartTypes={counterpartTypeLabels(
          state.profile.relationshipType,
          state.direction,
          relationshipTypes,
          (slug) => resolveIdentity(slug).label,
          state.profile.counterpartTypes
        )}
      />
    ) : renderer === 'parts' ? (
      <StoryPartsList
        sectionId={section.id}
        entityId={entityId}
        relationshipType={state.profile.relationshipType}
        direction={state.direction}
        counterpartTypes={state.profile.counterpartTypes}
        rows={state.rows}
        total={state.total}
      />
    ) : renderer === 'chips' ? (
      <ul
        className={`grid gap-2 ${sectionGridClass(section)}`}
        data-testid={`relationship-chips-${section.id}`}
      >
        {state.rows.map((row) => {
          const identity = resolveIdentity(row.counterpart.entityTypeId);
          const surface = identitySurface(identity.slug);
          // The FIRST configured edge column is the chip's one detail slot: a pill has
          // room for one qualifier, and the author's order says which. Unlike a table
          // row, a chip shows the detail ONLY when there is a real value — an em-dash
          // filler reads as clutter dangling off a pill, where a table cell needs it to
          // hold the column's alignment.
          const detailCell = columns.length > 0 ? edgeValueOf(row, columns[0].field) : null;
          const detail = detailCell && detailCell.kind !== 'absent' ? detailCell : null;
          return (
            <li key={row.relationshipId} className="flex min-w-0 items-center gap-1">
              <CounterpartLink
                entityId={entityId}
                row={row}
                via="relationship-chip"
                testId={`relationship-chip-${row.relationshipId}`}
                className={clsx(
                  'flex h-10 min-w-0 flex-1 items-center gap-1.5 rounded-lg px-2.5 ring-1',
                  'text-[12px] font-bold hover:brightness-110',
                  surface.className
                )}
                style={surface.style}
              >
                <DynamicIcon
                  icon={identity.icon}
                  aria-hidden="true"
                  className="size-3.5 shrink-0"
                />
                {/* `text-text`, never the hue — the pair the contrast gate measures. */}
                <span className="min-w-0 flex-1 truncate text-text">
                  {counterpartTitle(row, untitled)}
                </span>
                <AnalysisStatusBadge
                  info={readAnalysisStatus(row.counterpart)}
                  data-testid={`relationship-chip-analysis-status-${row.relationshipId}`}
                />
                {detail !== null ? (
                  <span
                    className="hidden min-w-0 max-w-[45%] truncate text-micro-1 font-medium text-ev-micro-muted @min-[640px]:inline"
                    data-testid={`relationship-chip-detail-${row.relationshipId}`}
                  >
                    <EdgeValue cell={detail} />
                  </span>
                ) : null}
              </CounterpartLink>
              <InterviewRangeLink row={row} />
            </li>
          );
        })}
      </ul>
    ) : renderer === 'list' ? (
      <ul className="divide-y divide-[var(--surface-border)]">
        {state.rows.map((row) => (
          <li key={row.relationshipId} className="flex items-center gap-1">
            <CounterpartLink
              entityId={entityId}
              row={row}
              via="relationship-row"
              testId={`relationship-row-${row.relationshipId}`}
              className={clsx(
                'flex min-h-[44px] min-w-0 flex-1 items-center gap-2 px-1 py-1.5',
                'text-[12.5px] text-text hover:bg-[var(--surface-bg-hover)]'
              )}
            >
              <span className="min-w-0 flex-1 truncate font-semibold">
                {counterpartTitle(row, untitled)}
              </span>
              <AnalysisStatusBadge
                info={readAnalysisStatus(row.counterpart)}
                data-testid={`relationship-row-analysis-status-${row.relationshipId}`}
              />
              {row.counterpart.subtitle ? (
                <span className="hidden min-w-0 max-w-[40%] truncate text-micro-1 text-ev-micro-muted @min-[640px]:inline">
                  {row.counterpart.subtitle}
                </span>
              ) : null}
              {columns.map((column) => (
                <span key={column.field} className="shrink-0">
                  <EdgeValue cell={edgeValueOf(row, column.field)} />
                </span>
              ))}
            </CounterpartLink>
            <InterviewRangeLink row={row} />
          </li>
        ))}
      </ul>
    ) : (
      <>
        {/*
        The columns come from the SAME declaration the skeleton divides by
        (`sectionGridClass` → this section's `SkeletonSpec.grid`). A fix
        corrected `RELATIONSHIP_CARDS_SKELETON` from `mode: 'items'` — six cards reserved
        `6 × 190 = 1140px` for two rendered rows — and hardcoding the class here would
        leave the two free to drift apart again.
      */}
        <div className={`grid gap-2 ${sectionGridClass(section)}`}>
          {cardModels.map(({ row, identity }) => {
            const model = counterpartCardModel(row, identity, untitled, cardContext);
            return (
              <CounterpartLink
                key={row.relationshipId}
                entityId={entityId}
                row={row}
                via="relationship-card"
                testId={`relationship-card-${row.relationshipId}`}
                className="block min-w-0"
              >
                <SectionEntityCard
                  model={model}
                  identity={identity}
                  cuedPosterUrl={cuedPosterFor(model.art)}
                />
              </CounterpartLink>
            );
          })}
        </div>
      </>
    );

  return (
    <div className="space-y-2">
      {count}
      {body}
      {/* `parts` reads every page itself and says "N of M" only while it cannot. */}
      {renderer === 'parts' ? null : (
        <RelationshipFooter
          sectionId={section.id}
          footer={state.footer}
          expanded={state.expanded}
          onExpand={state.expand}
        />
      )}
    </div>
  );
}
