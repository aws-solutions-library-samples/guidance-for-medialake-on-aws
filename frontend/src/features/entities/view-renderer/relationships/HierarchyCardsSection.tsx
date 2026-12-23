/**
 * `hierarchy-cards` — the PART_OF chain as cards. **No query at all.**
 *
 * It reads `summary.ancestry`, which is the SAME source as the header breadcrumb,
 * so the trail and the cards cannot disagree — and it costs zero requests. That is
 * not an optimisation, it is the reason the component exists in this shape:
 * `sectionSkeletons.ts`'s `ancestryChainLength` already resolves this section's
 * height against the same array, and `groupCounts`' hierarchy arm counts the same
 * chain.
 *
 * **Ancestors only** — the chain walks UP, which is exactly what the design system's Episode
 * reference asks for ("Season / Series cards"). Ordering, the untitled fallback and
 * the tombstone rule are `relationshipSectionModel.hierarchyCards`'.
 *
 * Titles are NOT run through `ancestry.ts`'s `truncateCrumb`: 28 characters is the
 * budget for a crumb sharing one wrapping line, and a card slot both has more room
 * and truncates itself (with the full title in `title`).
 *
 * `chain` carries **no thumbnail**, so the card is always the type monogram —
 * `ancestorCardModel` states that once rather than each slot inventing it.
 *
 * The card itself is `SectionEntityCard`, the same component (and therefore the same
 * size, chrome and detail toggle) that a relationship row and the entities list draw.
 * This section used to draw `CompactEntityCard` inside its own `CardConfigProvider`
 * and read the detail toggle separately, so an ancestry chain and the participants
 * below it were two different cards on one page and the toggle moved only one.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { SectionEntityCard } from '../SectionEntityCard';
import { ancestorCardModel } from './relationshipSectionModel';
import type { EntityIdentity } from '../identity';
import { Skeleton } from '@/shared/components/ui/primitives';
import type { ViewComponentProps } from '../componentContract';
import { useEntityIdentityResolver } from '../identity';
import { sectionGridClass, sectionSkeletonHeight } from '../sectionSkeletons';
import { trackPivotNavigation } from '../telemetry';
import { RelationshipEmpty, RelationshipUnbound } from './RelationshipChrome';
import {
  hierarchyCards,
  relationshipProfileOf,
  type HierarchyCard,
} from './relationshipSectionModel';

export function HierarchyCardsSection({ section, entityId, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const resolveIdentity = useEntityIdentityResolver();
  const profile = relationshipProfileOf(section);
  // Page-scoped card-detail toggle (header `⋯`) — hides the ancestor name label,
  // leaving the type-gradient card + badge. Read before the early returns is fine;
  // it is a store selector, not conditional.

  if (profile === null) return <RelationshipUnbound sectionId={section.id} />;

  /*
    The summary races view resolution, so this component renders BEFORE its
    only data source lands. It must not answer "no ancestors" while the read is
    still in flight — that is a claim, and this section's whole job is to say where
    the entity sits in a hierarchy. So the pending state is its own state, sized
    from the SAME skeleton table the lazy placeholder used, so nothing reflows when
    the cards arrive.
  */
  if (summary === undefined) {
    return (
      <div data-testid={`hierarchy-pending-${section.id}`}>
        <Skeleton variant="rectangular" height={`${sectionSkeletonHeight(section)}px`} />
      </div>
    );
  }

  const cards = hierarchyCards(
    summary.ancestry,
    profile.relationshipType,
    t('VIEW_RENDERER.UNTITLED_ENTITY')
  );

  if (cards.length === 0) {
    return (
      <RelationshipEmpty
        sectionId={section.id}
        label={section.label || t('VIEW_RENDERER.UNTITLED_SECTION')}
        canLink={summary.actions?.link === true}
      />
    );
  }

  return (
    <>
      {/*
        The columns come from the SAME declaration the placeholder divides by
        (`sectionGridClass` → this section's `SkeletonSpec.grid`). The class was hardcoded
        here while the spec was `mode: 'items'`, so three cards reserved 270px for what
        renders as one or two 90px rows — and this was the only grid class in the feature
        the skeleton registry did not own, i.e. the one grid that could still drift.
      */}
      <div
        data-testid={`hierarchy-cards-${section.id}`}
        className={`grid gap-2 ${sectionGridClass(section)}`}
      >
        {cards.map((card) => (
          <HierarchyCardSlot
            key={card.key}
            card={card}
            entityId={entityId}
            relationshipType={profile.relationshipType}
            identity={resolveIdentity(card.entityTypeId)}
          />
        ))}
      </div>
    </>
  );
}

/**
 * One ancestor card.
 *
 * A `Link` for a live ancestor; a plain `<span>` with `data-tombstone="true"` and
 * `italic opacity-70` for a soft-deleted one — the identical treatment
 * `EntityBreadcrumb` gives a tombstoned crumb, because a tombstone has no live
 * target and a link into a 404 is the one thing the platform rule forbids.
 *
 * Not `CounterpartLink`: that takes a `RelationshipSectionRow`, and an ancestry
 * node is a different (smaller) shape off the summary. Faking a row to reuse the
 * component would put an invented `relationshipId` into pivot telemetry.
 */
function HierarchyCardSlot({
  card,
  entityId,
  relationshipType,
  identity,
}: {
  card: HierarchyCard;
  entityId: string;
  relationshipType: string;
  identity: EntityIdentity;
}) {
  const { t } = useI18n('entities');
  /*
    The SAME card model a relationship row produces, so an ancestor and a participant on one
    page are one card drawn one way. `ancestorCardModel` states what the chain cannot carry
    (no thumbnail, so always a monogram) rather than each slot inventing it.
  */
  const model = ancestorCardModel(card, identity);

  if (card.isTombstone || !card.entityId) {
    return (
      <span
        data-testid={`hierarchy-card-${card.key}`}
        data-tombstone="true"
        className="block min-w-0 italic opacity-70"
      >
        <SectionEntityCard model={model} identity={identity} />
        {/*
          TEXT, because `italic opacity-70` and a `data-` attribute reach no
          assistive technology — a deleted ancestor would otherwise announce
          identically to a live one, differing only by the absence of a link.
          Shares the graph list's key so the phrasing cannot drift across the
          surfaces that state this fact.
        */}
        <span className="sr-only">{t('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT')}</span>
      </span>
    );
  }

  return (
    <Link
      to="/metadata/entities/$entityId"
      params={{ entityId: card.entityId }}
      data-testid={`hierarchy-card-${card.key}`}
      className="block min-w-0"
      onClick={() =>
        trackPivotNavigation({
          fromEntityId: entityId,
          toEntityId: card.entityId,
          via: 'hierarchy-card',
          relationshipType,
        })
      }
    >
      <SectionEntityCard model={model} identity={identity} />
    </Link>
  );
}
