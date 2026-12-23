/**
 * `relationship-list` — rows, 2:3 poster cards, or type-tinted chips; and a story's
 * `parts` (`StoryPartsList`) and `proposals` (`StoryProposalsSection`, two reads).
 *
 * One registry key, several renderer values, one component: `list` draws hairline
 * rows, `tiles` a dense grid of small thumbnail tiles (about twice the density of `cards`), `cards` and `map-linked-cards` draw a `SectionEntityCard` grid, and `chips`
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
 * ## `map-linked-cards` renders cards with a ⌖ that pans the linked map
 *
 * The first version rendered these as plain cards and recorded the ⌖ as a residual: the pan
 * affordance needs a map section to pan, and there was none. The `map` component now
 * reads a relationship, so the affordance is built — and
 * built HONESTLY: a card's ⌖ renders only when a map on the same `(relationshipType,
 * direction)` link key is mounted and listening (`useHasPanTarget`) AND the card's
 * counterpart has a `geo` to pan to. Anything else would be a button that moves nothing.
 * It sits beside the card's anchor, never inside it, because a button nested in a link
 * is invalid HTML and would swallow the navigation.
 *
 * ## A card wears its pin's number while a map draws that pin
 *
 * Every card renderer on the link bus shows, at its top-left, the number (and category
 * ring) a linked map gives its counterpart's pin, in the pin's own face — so a reader
 * matches card and pin without hovering. Only while a map on the page DRAWS that pin as
 * its own number (the bus `pins` channel): no badge without a map, on a placeholder or
 * loading map, or for a pin merged into a cluster, because a number nobody can find on a
 * map is noise.
 *
 * ## Linking
 *
 * Every renderer here is on the link bus unless `linking: false`: hovering or focusing a
 * row/card/chip PUBLISHES its counterpart (a linked map raises that pin), the matching
 * counterpart hovered elsewhere outlines here, and a timeline's period brush FADES the
 * rows whose edge period lies wholly outside it. Only `transform`/`opacity`/`box-shadow`
 * change, never layout.
 *
 * ## The card is the SAME card the entities list draws
 *
 * `SectionEntityCard` — the one component every card-drawing section uses, which delegates
 * to `PresentationCard`, the entities list's own card, fed by an `EntityCardModel`
 * (`EntitySection` → `entityCardModel`). It used to be `CompactEntityCard` inside a
 * `CardConfigProvider`, which meant one person rendered as two visibly different cards
 * depending on whether you were looking at the list or at a detail page's section. The
 * model comes from `counterpartCardModel`, which projects the row's counterpart snapshot
 * and leaves verification honestly empty. Its summary rows are the LINK's own fields — the
 * section's `edgeFields`, formatted here (`edgeCellText`) — because a counterpart snapshot
 * carries no metadata of its own; a `map-linked-cards` depiction card therefore shows its
 * scope and period, which is what mockup B drew and what the shipped page authors.
 *
 * No `CardConfigProvider`: `PresentationCard` takes its box and fit as PROPS precisely so
 * it can render without one (its own docstring says so), and the list renders it that way
 * too. The card stays inside `CounterpartLink`, so middle-click, copy-link and the
 * tombstone treatment are unchanged — `CardRoot` without `onPress` is a
 * `div role="article"`, so nothing interactive is nested inside the anchor.
 */

import { clsx } from 'clsx';
import { LocateFixed } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { SectionEntityCard } from '../SectionEntityCard';
import { edgeCellText } from '../edgeDates';
import { useCuedPosterResolver } from '../../model/cuedPoster';
import { readAnalysisStatus } from '../../model/analysisStatus';
import { AnalysisStatusBadge } from '../../components/AnalysisStatusBadge';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import type { ViewComponentProps } from '../componentContract';
import { sectionPrimaryCount } from '../groupCounts';
import { identitySurface, useEntityIdentityResolver } from '../identity';
import { useHasPanTarget, useLinkedPinBadge, useSectionLink } from '../linking/LinkBusContext';
import { sectionLinkKey } from '../linking/linkBus';
import {
  CATEGORY_RING_CLASS,
  PIN_FACE_CLASS,
  edgePeriodOf,
  isOutsideBrush,
} from '../linking/linkedRows';
import { sectionGridClass } from '../sectionSkeletons';
import { useSectionFlags } from '../SectionVisibilityContext';
import { SectionErrorState } from '../ViewSection';
import {
  CounterpartLink,
  EdgeValue,
  RelationshipCount,
  RelationshipEmpty,
  RelationshipFooter,
  RelationshipPending,
  RelationshipUnbound,
  RelationshipUnpublished,
} from './RelationshipChrome';
import {
  counterpartCardModel,
  canUnlinkRows,
  counterpartTitle,
  counterpartTypeLabels,
  interviewCardContext,
  relationshipSectionHeading,
  counterpartSubtitle,
  edgeColumns,
  edgeValueOf,
  populatedEdgeColumns,
  previewKindOfListRenderer,
  relationshipPreviewSize,
  rendererOf,
} from './relationshipSectionModel';
import { useRelationshipSection } from './useRelationshipSection';
import { InterviewRangeLink } from './InterviewRangeLink';
import { UnlinkButton } from './UnlinkRelationship';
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
  const state = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize,
    reportEmpty: true,
  });
  const { hideEmptyFields } = useSectionFlags(section);
  // The link bus — `null` key (linking off, or direction undecided) makes
  // every read below `null` and every publish a no-op.
  const link = useSectionLink(
    sectionLinkKey(
      section,
      state.profile?.relationshipType,
      state.direction,
      state.isDirectionDecided
    )
  );
  const mapListening = useHasPanTarget(link.key);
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
    cardModels.map(
      ({ row, identity }) => counterpartCardModel(row, identity, '', [], cardContext).art
    )
  );

  if (state.profile === null) return <RelationshipUnbound sectionId={section.id} />;
  if (state.isUnpublished) {
    return (
      <RelationshipUnpublished
        sectionId={section.id}
        relationshipType={state.profile?.relationshipType ?? ''}
      />
    );
  }

  // Held until the direction is a decision — see `useRelationshipSection`'s doc.
  if (!state.isDirectionDecided) return <RelationshipPending section={section} />;

  // A story relationship section ships without a label and reads its default heading.
  const label = relationshipSectionHeading(section, t, t('VIEW_RENDERER.UNTITLED_SECTION'));
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const columns = populatedEdgeColumns(
    edgeColumns(state.profile, humanizeFieldName),
    state.rows,
    hideEmptyFields
  );
  const unlinkable = canUnlinkRows(summary, state.direction, Boolean(state.profile.via));

  /*
    The linked treatment, shared by all four renderers. Publishing on hover AND focus, so
    the linked highlight follows the keyboard too. `outsideBrush` is per ROW —
    one row is one edge, and its own period is what the brush is about.
  */
  const linkHandlers = (counterpartId: string) => ({
    onMouseEnter: () => link.publishHover(counterpartId),
    onMouseLeave: () => link.publishHover(null),
    onFocus: () => link.publishHover(counterpartId),
    onBlur: () => link.publishHover(null),
  });
  const outsideBrush = (row: (typeof state.rows)[number]) =>
    isOutsideBrush([edgePeriodOf(row)], link.brush);
  const linkedState = (row: (typeof state.rows)[number]) => ({
    'data-outside-brush': outsideBrush(row) ? 'true' : 'false',
    'data-highlighted': link.hover === row.counterpart.entityId ? 'true' : 'false',
  });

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
        // A two-hop section cannot be linked into: its rows are the SECOND hop's links.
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
    ) : renderer === 'parts' ? (
      <StoryPartsList
        sectionId={section.id}
        entityId={entityId}
        relationshipType={state.profile?.relationshipType ?? ''}
        direction={state.direction ?? ''}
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
            <li
              key={row.relationshipId}
              className={clsx(
                'flex min-w-0 items-center gap-1 rounded-lg transition-opacity duration-150 motion-reduce:transition-none',
                outsideBrush(row) && 'opacity-40',
                link.hover === row.counterpart.entityId && 'ring-2 ring-ev-selection'
              )}
              {...linkedState(row)}
              {...linkHandlers(row.counterpart.entityId)}
            >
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
    ) : renderer === 'tiles' ? (
      <ul
        className={`grid gap-2 ${sectionGridClass(section)}`}
        data-testid={`relationship-tiles-${section.id}`}
      >
        {cardModels.map(({ row, identity }) => {
          const model = counterpartCardModel(row, identity, untitled, [], cardContext);
          const surface = identitySurface(identity.slug);
          return (
            <li
              key={row.relationshipId}
              className={clsx(
                'min-w-0 rounded-lg transition-opacity duration-150 motion-reduce:transition-none',
                outsideBrush(row) && 'opacity-40',
                link.hover === row.counterpart.entityId && 'ring-2 ring-ev-selection'
              )}
              {...linkedState(row)}
              {...linkHandlers(row.counterpart.entityId)}
            >
              <CounterpartLink
                entityId={entityId}
                row={row}
                via="relationship-tile"
                testId={`relationship-tile-${row.relationshipId}`}
                className="block min-w-0 rounded-lg hover:brightness-110"
              >
                {/* The thumbnail, or the type-tinted monogram when the counterpart has no
                    art. Decorative: the name below is the tile's accessible name. */}
                <span
                  aria-hidden="true"
                  className={clsx(
                    'flex aspect-square w-full items-center justify-center overflow-hidden rounded-lg ring-1',
                    model.thumbnail === null && surface.className
                  )}
                  style={model.thumbnail === null ? surface.style : undefined}
                >
                  {model.thumbnail !== null ? (
                    <img
                      src={model.thumbnail}
                      alt=""
                      loading="lazy"
                      className="size-full object-cover"
                      data-testid={`relationship-tile-art-${row.relationshipId}`}
                    />
                  ) : (
                    <span
                      className="text-[13px] font-extrabold text-text"
                      data-testid={`relationship-tile-monogram-${row.relationshipId}`}
                    >
                      {model.monogram}
                    </span>
                  )}
                </span>
                <span className="mt-1 block truncate text-[11.5px] font-semibold text-text">
                  {model.title}
                </span>
                {model.subtitle ? (
                  <span
                    className="block truncate text-micro-1 text-ev-micro-muted"
                    data-testid={`relationship-tile-subtitle-${row.relationshipId}`}
                  >
                    {model.subtitle}
                  </span>
                ) : null}
              </CounterpartLink>
            </li>
          );
        })}
      </ul>
    ) : renderer === 'list' ? (
      <ul className="divide-y divide-[var(--surface-border)]">
        {state.rows.map((row) => (
          <li
            key={row.relationshipId}
            className={clsx(
              'group/row flex items-center gap-1 transition-opacity duration-150 motion-reduce:transition-none',
              outsideBrush(row) && 'opacity-40',
              link.hover === row.counterpart.entityId && 'bg-[var(--surface-bg-hover)]'
            )}
            {...linkedState(row)}
            {...linkHandlers(row.counterpart.entityId)}
          >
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
              {counterpartSubtitle(row.counterpart) ? (
                <span className="hidden min-w-0 max-w-[40%] truncate text-micro-1 text-ev-micro-muted @min-[640px]:inline">
                  {counterpartSubtitle(row.counterpart)}
                </span>
              ) : null}
              {row.via?.title ? (
                <span
                  className="min-w-0 max-w-[40%] shrink truncate text-micro-1 text-ev-micro-muted"
                  data-testid={`relationship-row-via-${row.relationshipId}`}
                >
                  {t('VIEW_RENDERER.RELATIONSHIP_VIA_INLINE', { title: row.via.title })}
                </span>
              ) : null}
              {columns.map((column) => (
                <span key={column.field} className="shrink-0">
                  <EdgeValue cell={edgeValueOf(row, column.field)} />
                </span>
              ))}
            </CounterpartLink>
            <InterviewRangeLink row={row} />
            {unlinkable ? (
              <UnlinkButton
                entityId={entityId}
                relationshipType={state.profile?.relationshipType ?? ''}
                direction={state.direction ?? ''}
                relationshipId={row.relationshipId}
                name={counterpartTitle(row, untitled)}
              />
            ) : null}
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
            const model = counterpartCardModel(
              row,
              identity,
              untitled,
              // The link's own fields as the card's summary rows, in the author's order —
              // led, on a two-hop row, by the entity it was reached through.
              [
                ...(row.via?.title
                  ? [
                      {
                        id: 'via',
                        label: t('VIEW_RENDERER.RELATIONSHIP_VIA'),
                        value: row.via.title,
                      },
                    ]
                  : []),
                ...columns.map((column) => ({
                  id: column.field,
                  label: column.label,
                  value: edgeCellText(edgeValueOf(row, column.field)),
                })),
              ],
              cardContext
            );
            // The ⌖ only when it can do something: a linked map is listening AND this
            // counterpart has a projected point to pan to (see the module doc).
            const canPan =
              renderer === 'map-linked-cards' &&
              mapListening &&
              row.counterpart.geo !== null &&
              row.counterpart.geo !== undefined;
            return (
              <div
                key={row.relationshipId}
                data-testid={`relationship-card-slot-${row.relationshipId}`}
                className={clsx(
                  'relative min-w-0 rounded-xl transition-opacity duration-150 motion-reduce:transition-none',
                  outsideBrush(row) && 'opacity-40',
                  link.hover === row.counterpart.entityId && 'ring-2 ring-ev-selection'
                )}
                {...linkedState(row)}
                {...linkHandlers(row.counterpart.entityId)}
              >
                <CounterpartLink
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
                {canPan ? (
                  <Button
                    variant="secondary"
                    size="sm"
                    onPress={() => link.requestPan(row.counterpart.entityId)}
                    aria-label={t('VIEW_RENDERER.MAP_PAN_TO', { title: model.title })}
                    data-testid={`relationship-card-pan-${row.relationshipId}`}
                    className="absolute right-1.5 top-1.5 z-20 h-7 min-w-0 px-1.5 shadow-sm"
                  >
                    <LocateFixed aria-hidden="true" className="size-3.5" />
                  </Button>
                ) : null}
                <LinkedPinBadge
                  linkKey={link.key}
                  counterpartId={row.counterpart.entityId}
                  testId={`relationship-card-pin-${row.relationshipId}`}
                />
              </div>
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

/**
 * The number a linked map shows for this card's counterpart, worn on the card as the
 * same pin face and category ring, so card and pin match at a glance — or nothing, when
 * no map on the page is drawing that pin (see the link bus `pins`). Decorative: the map's
 * keyboard pin list already names every pin with its title.
 */
function LinkedPinBadge({
  linkKey,
  counterpartId,
  testId,
}: {
  linkKey: string | null;
  counterpartId: string;
  testId: string;
}) {
  const { t } = useI18n('entities');
  const badge = useLinkedPinBadge(linkKey, counterpartId);
  if (badge === null) return null;
  return (
    <span
      aria-hidden="true"
      title={t('VIEW_RENDERER.MAP_PIN_BADGE', { index: badge.index })}
      data-testid={testId}
      data-pin-index={badge.index}
      className={clsx(
        'pointer-events-none absolute left-1.5 top-1.5 z-20 shadow-sm',
        PIN_FACE_CLASS,
        badge.slot !== null && ['ring-2', CATEGORY_RING_CLASS[badge.slot]]
      )}
    >
      {badge.index}
    </span>
  );
}
