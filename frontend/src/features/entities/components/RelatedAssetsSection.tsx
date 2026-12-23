/**
 * Related assets on an entity page — the SHARED asset card, not a local one.
 *
 * An entity's asset edges used to render as text rows identical to its entity
 * edges ("Appears In — to AD_0100"), which is the least useful form the
 * information has when what the reader wants is the footage.
 *
 * ## It is `CompactAssetCard`, and that matters more than it sounds
 *
 * The first cut of this row was a purpose-built tile. That was the wrong call:
 * an asset should look and behave the same everywhere in the product, and the
 * shared family already carries thumbnails with `srcset`, status chips, the
 * type/duration badges, the progress strip and — through `MediaRenderer` — the
 * whole bounded-preview playback story. Rebuilding those by hand meant
 * maintaining a second, worse answer to every one of them.
 *
 * The objections recorded against reuse in `view-renderer/assets/AssetTile.tsx`
 * were re-checked, one at a time, and only one still stood:
 *
 * | Objection | Now |
 * |---|---|
 * | `MediaRenderer` mounts Omakase players in view | **Stands, but bounded.** They are Omakase `stamp` players, not native `<video>`, and visibility does mount them. What makes it safe is the ceiling: poster by default, admission through `useCardPlayerSlot` into a capped LRU pool (`MAX_LIVE_CARD_PLAYERS`), released on scroll-away. |
 * | Global selection is not suppressible | **Fixed at the source.** The families now gate the ring on `selectable`, so a card with no selection control cannot paint selection state set on another screen. |
 * | `CardOverlay` renders unconditionally | Not an affordance — a `pointer-events-none` hover gradient, `aria-hidden` when empty. |
 * | `AssetCardData` needs four fabricated fields | **Stale.** `transformAssetToCardData` already exists and is what every other surface uses. |
 *
 * `CardConfigProvider` is not optional: `useCardConfig` throws outside one. It is
 * `sizeMode="fixed"` because this is an EMBEDDED grid — inheriting the user's
 * assets-page card-size preference would let an unrelated toolbar resize a
 * section of the entity page. Same reasoning, same settings as
 * `RelationshipListSection` next door and the dashboard widgets.
 *
 * ## The caption carries the RELATIONSHIP, which the asset cannot
 *
 * "Shot For" / "Depicts" is a property of the edge, not of the asset, so it
 * cannot arrive through `AssetCardData`. It goes through the family's `caption`
 * slot, which exists for exactly this.
 *
 * ## Navigation is `onPress`, not an anchor
 *
 * `CardRoot` owns press/hover/focus and is a `role="article"` with `tabIndex=0`;
 * nesting a `Link` inside it would make every card two tab stops, the second of
 * which takes a focus ring and does nothing on Enter. So the row navigates
 * imperatively, as every other card grid does. The cost is honest: middle-click
 * and "open in new tab" are not available on a card, here or anywhere else in
 * the product.
 *
 * ## No marker bars, and it is a DATA gap
 *
 * Nothing on the wire pairs a time with an asset on an entity page — see
 * `view-renderer/support/supportSectionModel.ts` for the four verified blockers.
 * {@link relationshipTimecodeMs} reads a real value if one ever appears and shows
 * it in the caption; a bar positioned against a duration nobody sent would be
 * invented geometry.
 */

import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { Star, Trash2 } from 'lucide-react';
import { useAsset } from '@/features/asset-detail/api/queries';
import { transformAssetToCardData } from '@/features/assets/utils/transformAsset';
import { CardConfigProvider, CompactAssetCard } from '@/shared/components/cards';
import { Button, Chip } from '@/shared/components/ui/primitives';
import { formatTimecode } from '@/shared/utils/format';
import { useI18n } from '@/i18n';
import { serializeRangeParts } from '@/shared/player/searchMatchBar';
import { edgeGuestSeconds } from '@/shared/utils/edgeTime';
import {
  relationshipEndSeconds,
  relationshipPartsSeconds,
  relationshipStartSeconds,
  relationshipTimecodeMs,
  type RelatedAssetRelationship,
} from './related-asset-model';

/**
 * One related asset.
 *
 * Its own component because the asset read is per row and hooks cannot be called
 * inside a `map`. An asset the caller cannot read (deleted, or out of scope)
 * still renders a card identifying WHICH asset it is, rather than vanishing.
 */
function RelatedAssetCard({
  relationship,
  isUnlinkPending,
  onUnlink,
  isPrimary,
  canSetPrimary,
  isSetPrimaryPending,
  onSetPrimary,
}: {
  relationship: RelatedAssetRelationship;
  isUnlinkPending: boolean;
  onUnlink: (relationshipId: string) => void;
  isPrimary: boolean;
  canSetPrimary: boolean;
  isSetPrimaryPending: boolean;
  onSetPrimary?: (assetId: string) => void;
}) {
  const { t } = useI18n(['entities', 'common']);
  const navigate = useNavigate();
  const { assetId } = relationship;
  const { data: asset } = useAsset(assetId);

  // The same projection every other surface uses. Before the read lands (or if it
  // fails) the card still names the asset by id — a blank card would be worse.
  const card = asset
    ? transformAssetToCardData(asset)
    : {
        id: assetId,
        filename: assetId,
        fileType: '',
        dateCreated: '',
        dateModified: '',
        type: 'unknown' as const,
      };

  // WHERE this edge sits in the asset, when it says so.
  //
  // `startTime` FIRST because it is the key the news-persona pipeline actually writes;
  // `timecodeStart` stays as the fallback for its own (OTIO / millisecond) contract. The
  // module doc used to record that no time ever reached here — that was true only because
  // the one reader looked at a key nothing populates.
  const startSeconds = relationshipStartSeconds(relationship.metadata);
  const endSeconds = startSeconds === null ? null : relationshipEndSeconds(relationship.metadata);
  const timecodeMs =
    startSeconds !== null ? startSeconds * 1000 : relationshipTimecodeMs(relationship.metadata);
  // A joined interview's parts, so the asset page and the card's player mark each.
  const partsSeconds = endSeconds === null ? null : relationshipPartsSeconds(relationship.metadata);
  const parts = serializeRangeParts(partsSeconds);
  // An interview edge's guest start: the card and the link open there, and the range
  // still covers the lead-in from the interview's start.
  const guestSeconds = edgeGuestSeconds(relationship.metadata, startSeconds, endSeconds);

  return (
    <CompactAssetCard
      data={
        startSeconds === null
          ? card
          : {
              ...card,
              cueSeconds: guestSeconds ?? startSeconds,
              ...(endSeconds === null ? {} : { cueEndSeconds: endSeconds }),
              ...(partsSeconds ? { cueParts: partsSeconds } : {}),
              ...(guestSeconds === null
                ? {}
                : { cueRangeStartSeconds: startSeconds, cueGuestSeconds: guestSeconds }),
            }
      }
      // The card player opens at this edge's time, with its range marked on its bar.
      // Opens the asset AT the moment this edge names, so an interview's one asset row is
      // "watch this interview" rather than "watch the programme it is buried in". `te`
      // rides along only with a `t` and only when above it — the route ignores it
      // otherwise. Still `onPress` rather than an anchor: `CardRoot` owns press/focus,
      // and nesting a link would make every card two tab stops (see the module doc).
      onPress={() =>
        void navigate({
          to: '/assets/$assetId',
          params: { assetId },
          ...(startSeconds === null
            ? {}
            : {
                search: {
                  t: guestSeconds ?? startSeconds,
                  ...(guestSeconds === null ? {} : { ts: startSeconds, gj: guestSeconds }),
                  ...(endSeconds === null ? {} : { te: endSeconds }),
                  ...(parts === undefined ? {} : { parts }),
                },
              }),
        })
      }
      caption={
        <>
          <Chip>{relationship.label}</Chip>
          {/* The entity's primary asset — the one driving its card thumbnail and
              key-art fallback. An inert chip; the override button renders on the
              OTHER rows. */}
          {isPrimary ? (
            <Chip
              variant="soft"
              data-testid={`related-asset-primary-${relationship.relationshipId}`}
            >
              {t('PRIMARY_ASSET.BADGE')}
            </Chip>
          ) : null}
          {/* Rendered only when a real value exists — see the module doc. */}
          {timecodeMs !== null ? (
            <span className="font-mono text-xs text-text-secondary">
              {formatTimecode(timecodeMs)}
            </span>
          ) : null}
          <span className="ml-auto flex items-center">
            {!isPrimary && canSetPrimary && onSetPrimary ? (
              <Button
                variant="ghost"
                onPress={() => onSetPrimary(relationship.assetId)}
                isDisabled={isSetPrimaryPending}
                data-testid={`related-asset-set-primary-${relationship.relationshipId}`}
              >
                <Star className="w-4 h-4" />
                <span className="sr-only">{t('PRIMARY_ASSET.SET')}</span>
              </Button>
            ) : null}
            {relationship.canUnlink ? (
              <Button
                variant="ghost"
                onPress={() => onUnlink(relationship.relationshipId)}
                isDisabled={isUnlinkPending}
              >
                <Trash2 className="w-4 h-4 text-danger" />
                <span className="sr-only">{t('RELATIONSHIPS.REMOVE')}</span>
              </Button>
            ) : null}
          </span>
        </>
      }
    />
  );
}

export interface RelatedAssetsSectionProps {
  relationships: RelatedAssetRelationship[];
  isUnlinkPending: boolean;
  onUnlink: (relationshipId: string) => void;
  /** The entity's primary asset id, for the "Primary" indicator. */
  primaryAssetId?: string | null;
  /** Whether the caller may re-point the primary (the entity `update` capability). */
  canSetPrimary?: boolean;
  isSetPrimaryPending?: boolean;
  onSetPrimary?: (assetId: string) => void;
}

/**
 * The related-assets row. Renders nothing when the entity has no asset edges, so
 * an entity graph made only of other entities is unchanged.
 */
export function RelatedAssetsSection({
  relationships,
  isUnlinkPending,
  onUnlink,
  primaryAssetId = null,
  canSetPrimary = false,
  isSetPrimaryPending = false,
  onSetPrimary,
}: RelatedAssetsSectionProps) {
  const { t } = useI18n(['entities', 'common']);
  if (relationships.length === 0) return null;

  return (
    <section className="space-y-2" data-testid="related-assets-section">
      <h2 className="text-sm font-semibold text-text">{t('RELATIONSHIPS.RELATED_ASSETS')}</h2>
      {/*
        `interactionMode: 'minimal'` drops the action bar — a card here offers no
        download/delete, those belong to the asset's own screen — and, with no
        `selectable`, no checkbox and no selection ring.
      */}
      <CardConfigProvider
        screenContext="entity"
        sizeMode="fixed"
        fixedConfig={{ size: 'small', interactionMode: 'minimal' }}
      >
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {relationships.map((relationship) => (
            <RelatedAssetCard
              key={relationship.relationshipId}
              relationship={relationship}
              isUnlinkPending={isUnlinkPending}
              onUnlink={onUnlink}
              isPrimary={primaryAssetId !== null && relationship.assetId === primaryAssetId}
              canSetPrimary={canSetPrimary}
              isSetPrimaryPending={isSetPrimaryPending}
              onSetPrimary={onSetPrimary}
            />
          ))}
        </div>
      </CardConfigProvider>
    </section>
  );
}
