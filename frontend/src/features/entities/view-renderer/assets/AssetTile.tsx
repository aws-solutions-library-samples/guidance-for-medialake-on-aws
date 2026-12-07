/**
 * `AssetTile` — an entity page's linked asset, rendered as the SHARED asset card.
 *
 * ## This used to be a purpose-built tile. The four reasons for that are now stale.
 *
 * The original tile was hand-built and its docstring listed four independently sufficient
 * objections to reusing the card family. Each was re-checked against the current code, and
 * `RelatedAssetsSection` had already reached the same verdict for the same reasons:
 *
 * | Original objection | Status now |
 * |---|---|
 * | `MediaRenderer` mounts Omakase players **in view** for video/audio | **Stale.** `VideoRenderer` shows a poster by default and arms ONE bounded player on demand through `useCardPlayerSlot`, released on scroll-away. |
 * | Global selection is not suppressible, so an embedded tile paints rings set on another screen | **Fixed at the source.** The families gate the ring on `selectable`, so a card with no selection control cannot show selection state. |
 * | `CardOverlay` / `CardStatusChip` render unconditionally, offering hover affordances a read-only preview must not | Not affordances — the overlay is a `pointer-events-none` gradient, and a status chip is information a linked asset genuinely has. |
 * | `AssetCardData` wants pre-formatted `fileSize` / `duration` / `dimensions` that `build_asset_display` does not emit, so reuse means fabricating four fields | **Resolved without fabricating anything.** {@link toAssetCardData} leaves them UNDEFINED, and every one is omit-empty in `CardMetadata` — absent renders nothing, where a placeholder would render a claim. |
 *
 * What the card brings that the tile re-implemented worse: `srcset` thumbnails, the status
 * chip, the type badge, the progress strip, and one media dispatch shared with every other
 * asset surface in the product.
 *
 * ## The anchor, and why the card is NOT pressable here
 *
 * The caller wraps this in `AssetLink`, a real `<a>` — which is what preserves middle-click and
 * "open in new tab" for a linked asset. So **no `onPress` is passed**: `CardRoot` derives
 * `focusable` from `Boolean(onPress)`, so an unpressable card is not a tab stop, and the
 * anchor stays the single stop for the cell. That is the designed escape from the original
 * tile's inherited complaint (a card nested in a link being two stops, the second of which
 * takes a focus ring and does nothing on Enter).
 *
 * ## Same anatomy as the `/assets` card — chip over the media, filename as the title
 *
 * The relationship context ("Has participant" / "Depicts") and the primary marker are
 * OVERLAID top-center on the media through the card's {@link CompactAssetCardProps.mediaOverlay}
 * slot — the same slot and styling the full {@link AssetCard} gives its file-type/duration
 * badges ({@link CardBadges} `overlay-center`). The filename rides the card's OWN label
 * (`showLabel` + `labelField="filename"`) as the title below the media, exactly where
 * `/assets` renders it. So a linked-asset tile, the same asset on `/assets`, and the entity
 * card on the list page all read as one card (chip up top, title below) rather than three
 * variants. The media box is SQUARE (the assets store default), set by the section's
 * `CardConfigProvider`. Both the label and the overlay are gated by the detail-view
 * "Hide card details" toggle (`config.showMetadata`).
 *
 * The overlay keeps the `asset-tile-role-*` testid the section suites assert on; the filename
 * is now the shared card's `compact-card-label`.
 *
 * ## What still cannot be shown, and is therefore not
 *
 * | AC element | Verdict | Why |
 * |---|---|---|
 * | thumb | **real** | `display.thumbnail`, the unsigned `/media/thumb/*` path, now with the card's own fallback chain. |
 * | type badge | **real** | the card's media badge, from `display.assetType`. |
 * | role tag | **real** | `row.relationshipType`, humanized — the role the asset plays for THIS entity. |
 * | mono filename | **real**, no longer mono | `display.title`, in the shared card's metadata register. The mono micro-type belonged to the bespoke tile; keeping it would have been the one remaining tell that a linked asset is not the same card as the same asset on `/assets`. |
 * | duration chip | **CUT** | not on `asset_display`, and not upstream either — `AssetIndexDocument` carries no duration, so this is a PIPELINE gap rather than a projection one. |
 * | tech line | **CUT** | no codec/resolution/bitrate on the row or upstream; `row.predicates` carries filterable fields only. |
 *
 * Neither cut is faked and neither is closed with a per-card fetch — the route's own docstring
 * forbids the section path from touching the asset domain.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { CompactAssetCard, CardBadges, useCardConfig } from '@/shared/components/cards';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import type { AssetSectionRow } from '../../api';
import { ASSET_GLYPHS, assetTypeGlyphKey, toAssetCardData } from './assetSectionModel';

/**
 * The type glyph over a neutral ground.
 *
 * Retained as an export because the section's EMPTY and tombstone states still paint it
 * outside a card. The card's own media handles the in-card fallback.
 *
 * **No per-asset-type colour.** The identity hue system is entity-type-only and gate-covered
 * for exactly 8 seeded slots, so an asset-type hue would be new colour outside the
 * contrast gate. Semantic tokens only.
 */
export function AssetGlyph({
  assetType,
  className,
}: {
  assetType: string | null | undefined;
  className?: string;
}) {
  const Glyph = ASSET_GLYPHS[assetTypeGlyphKey(assetType)];
  return <Glyph aria-hidden="true" className={clsx('text-ev-micro-muted', className)} />;
}

/**
 * One linked asset. The root carries the tile testid the section suites assert on; the
 * substance is the shared {@link CompactAssetCard}.
 */
export function AssetTile({
  row,
  isPrimary = false,
}: {
  row: AssetSectionRow;
  /** Whether this asset is the entity's primary (drives the entity's thumbnail). */
  isPrimary?: boolean;
}) {
  const { t } = useI18n('entities');
  const title = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const card = toAssetCardData(row, title);
  const role = row.relationshipType ? humanizeFieldName(row.relationshipType) : '';
  // The header `⋯` "Hide card details" toggle flows here via the grid's
  // CardConfigProvider. When off, the tile is media-only (no filename label, no
  // relationship chips), exactly as the `/assets` and entities-list cards drop
  // their text with metadata hidden.
  const { showMetadata } = useCardConfig();
  // The relationship context ("Has participant") and the primary marker, OVERLAID
  // top-center on the media — the same slot and styling the `/assets` card gives its
  // file-type/duration badges (`CardBadges` overlay-center), so a linked-asset tile
  // reads with the same anatomy: chip over the media, filename as the title below.
  const overlayBadges = [role, isPrimary ? t('PRIMARY_ASSET.BADGE') : ''].filter(Boolean);

  return (
    <div data-testid={`asset-tile-${row.relationshipId}`} className="min-w-0">
      <CompactAssetCard
        data={card}
        // No `onPress`: the caller's anchor navigates and owns the tab stop. See the doc.
        // The filename rides the card's OWN label slot (title below the media) — the same
        // place `/assets` renders it — instead of a bespoke caption line. Gated by the
        // detail-view metadata toggle.
        showLabel={showMetadata}
        /*
          Hover, like every card on the page. A related-assets tile that armed a player on
          visibility replaced its own thumbnail with a black box while the engine loaded —
          the same defect the entity cards had, and the reason one tile on a person page was
          mid-load while the cards beside it were stills.
        */
        armOn="hover"
        labelField="filename"
        mediaOverlay={
          showMetadata && overlayBadges.length > 0 ? (
            <CardBadges
              placement="overlay-center"
              badges={overlayBadges}
              // Keep the tile's testids the section suites assert on. The chips are inert
              // (`pointer-events-none` via CardBadges) so they stay legal inside the anchor.
              data-testid={`asset-tile-role-${row.relationshipId}`}
            />
          ) : undefined
        }
      />
    </div>
  );
}
