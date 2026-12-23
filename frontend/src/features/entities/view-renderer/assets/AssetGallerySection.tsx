/**
 * `asset-gallery` — the linked-asset tile grid (the design system's Location "Assets" card).
 *
 * A thin key component: `assetSectionModel.ts` owns the algebra, `useAssetSection.ts`
 * owns the read and the chip state, `AssetChrome.tsx` owns the states and the anchor,
 * and `AssetTile.tsx` owns the tile. What is left here is the order the pieces render
 * in and which branch a reader gets.
 *
 * **The grid's columns come from the SAME declaration the skeleton divides by**
 * (`sectionGridClass` → the section's own `SkeletonSpec.grid`, which carries both column
 * counts and the literal class together), which is the only thing that keeps a two-row grid
 * from sitting in a four-row placeholder. A fix corrected `asset-gallery` from
 * `mode: 'items'` (4 × 200 = 800px reserved for one ~200px row) to `mode: 'grid'`, and its
 * fix pass corrected the divisor from the design-width column count to the NARROW one,
 * because the class is two-tier and under-reserving is what moves the page.
 *
 * **No `CardConfigProvider` anywhere in this tree**, and no player is mounted — see
 * `AssetTile`'s docstring for the four reasons the card family was rejected.
 *
 * ## `selection` yes, `row` no
 *
 * `asset-gallery` is `is_asset`, so `selection` slots are legal on it and the checkbox +
 * selection toolbar render here exactly as they do on `asset-table` (shared state —
 * `useSectionSelection.ts`).
 *
 * It is NOT `offers_rows`, so a `row` slot on a gallery section is refused at publish with
 * ENTITYVIEW-039 and there is deliberately no per-tile `⋯` here. A gallery repeats items
 * with a counterpart id, so it COULD carry one — the reason it does not is that the UX
 * contract describes the per-row overflow for a table row and describes no per-tile
 * affordance, and inventing one is how a second, differently-behaved overflow menu appears.
 * Widening `ComponentContract.offers_rows` later is safe; it must land with the affordance.
 *
 * ## The checkbox is a SIBLING of the tile's anchor, not a child
 *
 * Each tile is wrapped in `AssetLink`, a real `<a>`. A checkbox inside an anchor is nested
 * interactive content — invalid HTML, and in practice the anchor swallows the click so the
 * box cannot be ticked. So the tile gets a `relative` wrapper, the anchor stays exactly as
 * it was, and the checkbox is absolutely positioned over it OUTSIDE the anchor.
 */

import { useI18n } from '@/i18n';
import { Star } from 'lucide-react';
import { Button, Checkbox, toast } from '@/shared/components/ui/primitives';
import { useSetPrimaryAsset } from '../../api';
import { slotsForSection } from '../actionSlots';
import type { ViewComponentProps } from '../componentContract';
import { isActionPermitted } from '../headerAffordances';
import { sectionGridClass } from '../sectionSkeletons';
import { SectionErrorState } from '../ViewSection';
import { useViewSurface } from '../ViewSurfaceContext';
import { WorkflowActionsMenu } from '../WorkflowActionsMenu';
import {
  AssetFooter,
  AssetLink,
  AssetPending,
  AssetSectionChrome,
  AssetSectionEmptyState,
} from './AssetChrome';
import { AssetTile } from './AssetTile';
import { Link } from '@/shared/components/navigation/spaceLinks';
import {
  assetCardAspectRatio,
  assetLinkSearch,
  assetStartSeconds,
  selectionLabel,
} from './assetSectionModel';
import { formatTimecode } from '@/shared/utils/format';
import { CardConfigProvider } from '@/shared/components/cards';
import { useShowEntityMetadata } from '@/stores/cardPreferencesStore';
import { useEntityIdentity } from '../identity';
import { keyArtWriteTarget } from '../metadata/metadataSectionModel';
import { resolveBinding } from '../headerBindings';
import { useAssetSection } from './useAssetSection';
import { useSectionSelection } from './useSectionSelection';

export function AssetGallerySection({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const state = useAssetSection({ section, entityId, summary });
  // Match the `/assets` grid: SQUARE media by default (the assets store default),
  // so a linked-asset tile is the same card shape as the same asset on `/assets`
  // and as the entities-list entity card. An author who explicitly set a portrait
  // aspect on the section still wins; only the unset/landscape default becomes square.
  const authoredAspect = assetCardAspectRatio(section);
  const cardAspectRatio = authoredAspect === 'portrait' ? 'portrait' : 'square';
  // Page-scoped card-detail toggle (the header `⋯` menu). Threaded into the grid's
  // fixed config so the filename label and relationship chips hide with it; the
  // media, its type badge and the primary/select affordances stay.
  const showCardMetadata = useShowEntityMetadata();
  const { launchWorkflow } = useViewSurface();
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');

  const selectionSlots = slotsForSection(summary, 'selection', section.id);
  const selection = useSectionSelection(
    state.rows.map((row) => row.assetId),
    selectionSlots.length > 0
  );

  // Primary asset (entity cards / key-art fallback). The indicator reads the
  // entity's own `primaryAssetId`; the override is gated on the SAME
  // server-evaluated, fail-closed `update` action as "Change key art" — both
  // curate the entity's presentation.
  const primaryAssetId = entity?.primaryAssetId ?? null;
  const canSetPrimary = isActionPermitted(summary, 'update');
  const setPrimary = useSetPrimaryAsset(entityId);

  // "The star always wins": explicit key art normally beats the primary asset in
  // the poster precedence, so favoriting while key art is set would change nothing
  // visible. Resolve this entity's key-art target (its type's {namespace, field})
  // and whether a value is CURRENTLY set — the same four-arm resolver the header
  // and backend use — so a favorite clears the override, but only when there is one
  // (no spurious versioned write, and no metadata-grant 403 on entities that have
  // no key art to clear).
  const identity = useEntityIdentity(entity?.entityTypeId);
  const keyArtField = identity.presentation?.thumbnailField;
  const keyArtTarget = keyArtWriteTarget(undefined, keyArtField, identity.sourceSchemaId);
  const keyArtIsSet = Boolean(keyArtField && resolveBinding(entity, keyArtField) !== null);
  const clearKeyArt = keyArtIsSet ? keyArtTarget : null;

  const handleSetPrimary = (assetId: string) => {
    setPrimary.mutate(
      { assetId, clearKeyArt },
      {
        onSuccess: () => toast.success(t('PRIMARY_ASSET.SET_SUCCESS')),
        onError: () => toast.error(t('PRIMARY_ASSET.SET_ERROR')),
      }
    );
  };

  let body: React.ReactNode;
  if (state.isError) {
    // A query error is not a thrown error, so it never reaches the section boundary.
    body = <SectionErrorState onRetry={state.refetch} />;
  } else if (state.isEmpty) {
    // Which of the two empties is `AssetSectionEmptyState`'s call, so the rule lives once
    // rather than in two byte-identical copies.
    body = <AssetSectionEmptyState sectionId={section.id} state={state} />;
  } else if (state.isPending) {
    // `isPending` LAST among the three: a placeholder-backed refetch (the expand) is
    // `isPending: false` with rows, and a settled-empty read is `isPending: false` too,
    // so this branch is only reached when there is genuinely nothing to show yet.
    body = <AssetPending section={section} />;
  } else {
    body = (
      <div
        data-testid={`asset-gallery-${section.id}`}
        className={`grid gap-2 ${sectionGridClass(section)}`}
      >
        {/* The shared asset card requires a config provider (`useCardConfig` throws
            without one) and this is an EMBEDDED grid: `sizeMode="fixed"` so the user's
            assets-page card-size preference cannot resize a section of the entity page,
            and `interactionMode: 'minimal'` so no action bar or selection chrome appears
            inside a cell whose anchor owns the interaction. Same settings, same reasons,
            as `RelatedAssetsSection` next door.

            `aspectRatio` follows the section's authored aspect so a gallery an author
            configured as 16:9 still reads as 16:9. */}
        <CardConfigProvider
          screenContext="entity"
          sizeMode="fixed"
          fixedConfig={{
            size: 'small',
            interactionMode: 'minimal',
            aspectRatio: cardAspectRatio,
            thumbnailScale: 'fit',
            showMetadata: showCardMetadata,
          }}
        >
          {state.rows.map((row) => (
            <div key={row.relationshipId} className="relative min-w-0">
              <AssetLink
                entityId={entityId}
                row={row}
                via="asset-card"
                testId={`asset-card-${row.relationshipId}`}
                className="block min-w-0 rounded-[10px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
              >
                <AssetTile
                  row={row}
                  isPrimary={primaryAssetId !== null && row.assetId === primaryAssetId}
                />
              </AssetLink>
              {(() => {
                // WHERE this appearance is, when the edge says so.
                //
                // Without it a person who speaks eleven times in one programme is eleven
                // identical tiles, which reads as a duplication bug rather than as eleven
                // moments. The tile is what makes the repetition meaningful; the offset is
                // already in the link.
                //
                // TOP-left, not bottom-left. The bottom edge is the card's own footer — the
                // type glyph and the tag chips — and a badge there sat on top of them. The
                // top edge carries only overlays, so the offset reads as chrome rather than
                // as something covering content.
                //
                // It SHIFTS RIGHT in selection mode, because the checkbox owns the corner
                // then. Offsetting is better than moving the badge elsewhere: the reader
                // learns one place to look for an offset, and selection is a transient mode.
                //
                // A sibling of the anchor like the other overlays (a link may not nest in
                // a link), and a link itself: it opens the asset at this time, with the
                // range marked, the same as the tile.
                const at = assetStartSeconds(row);
                if (at === null) return null;
                const time = formatTimecode(at * 1000);
                return (
                  <Link
                    to="/assets/$assetId"
                    params={{ assetId: row.assetId }}
                    search={assetLinkSearch(row)}
                    aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time })}
                    data-testid={`asset-tile-at-${row.relationshipId}`}
                    className={`absolute top-1.5 z-10 rounded bg-[var(--surface-bg)]/80 px-1 font-mono text-micro-2 text-text-secondary hover:text-text hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
                      selection.isEnabled ? 'left-8' : 'left-1.5'
                    }`}
                  >
                    {time}
                  </Link>
                );
              })()}
              {selection.isEnabled ? (
                // OUTSIDE the anchor — see the module doc. `bg-*/80` because the box sits
                // over artwork whose colour is unknowable, and an unbacked checkbox on a
                // pale thumbnail is invisible.
                <div className="absolute left-1.5 top-1.5 rounded bg-[var(--surface-bg)]/80 p-0.5">
                  <Checkbox
                    isSelected={selection.isSelected(row.assetId)}
                    onChange={(next) => selection.toggle(row.assetId, next)}
                    data-testid={`asset-tile-select-${row.relationshipId}`}
                    // The asset's title, not "select tile N": a reader tabbing the grid
                    // hears WHAT they are selecting.
                    aria-label={selectionLabel(row, untitled)}
                  />
                </div>
              ) : null}
              {canSetPrimary && row.assetId !== primaryAssetId ? (
                // A SIBLING of the anchor, like the checkbox — a button inside an anchor
                // is nested interactive content.
                //
                // BOTTOM-right, not top-right: a playable video/audio tile's own player
                // (the Omakase `stamp` chroming) puts its mute control at top-right, and
                // that control's internal stacking sits above this sibling regardless of
                // paint order, so a plain `right-1.5 top-1.5` div both visually overlapped
                // the mute icon AND lost the click to it (live report: the star looked
                // present but did nothing on a video tile). Bottom-right is outside the
                // player's own control zone (mute top-right, transport centered, scrubber
                // a thin strip along the very bottom edge) on every asset type, not just
                // video, so one position serves image/audio/video tiles alike.
                //
                // `z-20` — same as `CardSelectionCheckbox` — because the player's own DOM
                // can carry its own stacking context; matching a real, already-used card
                // z-index rather than a bare `absolute` is what makes this sibling
                // deterministically win the click instead of hoping paint order does.
                <div className="absolute bottom-1.5 right-1.5 z-20 rounded bg-[var(--surface-bg)]/80">
                  <Button
                    variant="ghost"
                    size="sm"
                    className="!h-6 !w-6 !p-0"
                    isDisabled={setPrimary.isPending}
                    onPress={() => handleSetPrimary(row.assetId)}
                    data-testid={`asset-tile-set-primary-${row.relationshipId}`}
                    aria-label={t('PRIMARY_ASSET.SET')}
                  >
                    <Star aria-hidden="true" className="h-3.5 w-3.5" />
                  </Button>
                </div>
              ) : null}
            </div>
          ))}
        </CardConfigProvider>
      </div>
    );
  }

  return (
    <div className="space-y-2">
      {/* Summary-borne, so it is on screen while the tiles are still in flight — and it
          follows the ACTIVE chip, which the jump-chip badge deliberately does not. */}
      <AssetSectionChrome sectionId={section.id} summary={summary} state={state} />
      {/* Byte-identical rule to `asset-table`'s: offered AND non-empty. The contract
          refuses an empty `assetIds` array, so the toolbar must not be pressable before
          there is a selection to send. */}
      {selection.isEnabled && selection.selected.length > 0 ? (
        <div
          data-testid={`asset-selection-toolbar-${section.id}`}
          className="flex items-center gap-2 rounded-lg border border-[var(--surface-border)] bg-[var(--surface-bg)] px-2 py-1.5"
        >
          <span className="text-micro-1 font-semibold text-text-secondary">
            {t('VIEW_RENDERER.WORKFLOW.SELECTED_COUNT', { count: selection.selected.length })}
          </span>
          <WorkflowActionsMenu
            slots={selectionSlots}
            onLaunch={(slot) =>
              launchWorkflow(slot, { placement: 'selection', assetIds: selection.selected })
            }
            testId={`asset-selection-run-workflow-${section.id}`}
          />
        </div>
      ) : null}
      {body}
      <AssetFooter
        sectionId={section.id}
        footer={state.footer}
        expanded={state.expanded}
        onExpand={state.expand}
      />
    </div>
  );
}
