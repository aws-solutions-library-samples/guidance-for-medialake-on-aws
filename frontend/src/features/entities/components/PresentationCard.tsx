/**
 * ONE entity card, for EVERY entity type, built to the SAME anatomy
 * as the asset card.
 *
 * ## Still no per-type card code
 *
 * Per-type cards were a hardcoded registry: `shared/components/cards/families/entity-headers`
 * mapped six slugs to six header components with a `DefaultHeader` for everything else — so a
 * tenant who authored a type in the Schema Builder got the generic fallback no matter what
 * they configured. This component takes an {@link EntityCardModel} and renders it; everything
 * that varies per type is DATA (the Presentation Block for content, the identity module for
 * tint and icon). **There is no branch in this file that names a slug**, and a test asserts it.
 *
 * ## The asset-card anatomy, slot for slot
 *
 * Read `families/AssetCard.tsx` beside this: the running order is deliberately identical, so
 * a grid mixing the two reads as one product rather than two components that happen to be
 * rectangles.
 *
 * | Slot | Asset card | Entity card |
 * |---|---|---|
 * | shell | {@link CardRoot} | same |
 * | media | {@link CardMedia} + `MediaRenderer` | same box + {@link KeyArt} |
 * | badge | {@link CardBadges} `overlay-center` (file type, duration) | the TYPE chip, `overlay-center` |
 * | scrim | {@link CardOverlay} | same |
 * | metadata | title `<h3>` + label/value rows | same, from the Block's `listColumns` |
 * | actions | {@link CardActionBar} `alwaysVisible` | same, entity actions |
 *
 * Three of those rows carry a decision worth naming:
 *
 * **The type chip is CENTERED, not cornered.** The asset card puts its badges at
 * `overlay-center` because the media CORNERS host interactive controls (status chip and
 * selection top-left, the stamp player's own controls at the bottom). An entity card hosts
 * none of those today, so a corner would be *available* — but matching the asset card's slot
 * is the point, and it keeps the corners free for the status/selection affordances an entity
 * card will eventually want. It stays {@link EntityTypeChip} rather than becoming a plain
 * `CardBadges` string because the tint and icon are what make two types "visibly different"
 * without per-type code.
 *
 * **The media CONTAINS rather than covers** (`imageFit="contain"` + `letterboxSrc`). A grid of
 * thumbnails cropped to a fixed ratio shows an arbitrary slice of each one — a wide still
 * becomes a detail of its own middle, which is actively misleading when the image IS the
 * identifying information. The empty bands are filled with a blurred copy of the same image,
 * exactly as asset cards do at `thumbnailScale: 'fit'`.
 *
 * **The media box is a FIXED asset-card box, and the media scales to fit inside it.** The
 * box comes from the shared {@link CardMedia} aspect lock — the same mechanism and the same
 * `AspectRatio` union `AssetCard` uses — so an entity card and an asset card in the same
 * grid are the same size. Inside it, `imageFit="contain"` scales the image up or down to fit
 * while keeping its OWN proportions, and `letterboxSrc` fills the leftover bands with a
 * blurred copy. Nothing is cropped and nothing is stretched.
 *
 * *This deliberately does NOT track the entity detail header's aspect.* An earlier revision
 * resolved `header.aspect` per type so a card matched the key art of the page it opens (4:5
 * for the seeded Person, 16:10 for Episode). It did match — and it made the entity grid a
 * different, taller shape than every asset grid in the product, with the card height varying
 * by type. Uniform card size across surfaces won; the cost, accepted knowingly, is that a
 * type whose header authors a non-square aspect reframes its image on click.
 *
 * ## The metadata rows
 *
 * Label/value rows in the asset card's own register (`text-card-metadata-label` /
 * `-value`), not the 3-column `<dl>` grid this card used to draw. The rows come from the
 * type's `listColumns`, so they stay author-driven; a MISS still renders its slot with an em
 * dash, because the slot belongs to the TYPE and cards of one type must line up. See
 * `model/entityCard.ts` for why that beats promoting the next column.
 */

import type { PressEvent } from 'react-aria';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';
import { Badge } from '@/shared/components/ui/primitives';
import { CardRoot } from '@/shared/components/cards/primitives/CardRoot';
import { CardMedia } from '@/shared/components/cards/primitives/CardMedia';
import { CardOverlay } from '@/shared/components/cards/primitives/CardOverlay';
import { CardActionBar } from '@/shared/components/cards/primitives/CardActionBar';
import { CardSelectionCheckbox } from '@/shared/components/cards/primitives/CardSelectionCheckbox';
import { CARD_TOKENS, tokenVar } from '@/shared/components/cards/tokens';
import type {
  AspectRatio,
  GenericCardAction,
  ThumbnailScale,
} from '@/shared/components/cards/types';

import type { EntityCardModel } from '../model/entityCard';
import { EntityCardMedia } from './EntityCardMedia';
import { AnalysisStatusBadge } from './AnalysisStatusBadge';
import { EntityTypeChip, type EntityIdentity } from '../view-renderer/identity';

/** What a missing summary value renders as. An em dash, not blank: the cell is deliberate. */
const NO_VALUE = '—';

/**
 * The card media's default box.
 *
 * `square` is `FIXED_DEFAULTS.aspectRatio` in `CardConfigContext` and the shipped default in
 * `cardPreferencesStore` — i.e. the size an asset card is on `/assets`. An entity card is the
 * same size as an asset card because it uses the same value through the same lock, not
 * because two numbers happen to agree.
 */
export const ENTITY_CARD_ASPECT: AspectRatio = 'square';

export interface PresentationCardProps {
  /** The card's content, derived from the type's Presentation Block. */
  model: EntityCardModel;
  /**
   * The type's resolved identity — label and icon.
   *
   * Passed in rather than looked up here so a grid of 60 cards resolves the catalog ONCE
   * (`useEntityIdentityResolver`) instead of subscribing 60 times, and so this component can
   * be rendered in a test without a QueryClient.
   */
  identity: EntityIdentity;
  /**
   * The media box, from the shared `AspectRatio` union. Defaults to
   * {@link ENTITY_CARD_ASPECT}.
   *
   * A prop rather than a `useCardConfig()` read because `EntitySection` deliberately renders
   * these cards with NO `CardConfigProvider` (its own docstring says so — the provider existed
   * for the old `EntityCard`'s orientation switches), and a card that threw there would take
   * the surface down. A grid that HAS a config passes its own value so the box and the grid's
   * row-height estimate can never disagree.
   */
  aspectRatio?: AspectRatio;
  /**
   * `fit` (default) contains the media inside the box and fills the leftover bands with a
   * blurred copy; `fill` covers the box, cropping to it.
   *
   * The same `ThumbnailScale` the asset card honours, so the Appearance dropdown's Fit/Fill
   * choice means the same thing on both. Prop rather than a config read for the reason above.
   */
  thumbnailScale?: ThumbnailScale;
  /**
   * Whether to render the metadata block (title, verification, subtitle, summary rows).
   *
   * `false` is the Appearance dropdown's "Show metadata" off — an image-only wall of cards.
   * The media, the type chip and the action bar remain, because those are navigation and
   * identification rather than metadata.
   *
   * @default true
   */
  showMetadata?: boolean;
  /** Hide only summary rows whose selected binding resolves to no value. */
  hideEmptyMetadataFields?: boolean;
  /** Group headers already identify the type, so grouped cards may omit the visual chip. */
  showTypeChip?: boolean;
  /** Another visible loaded row has the same normalized name and entity type. */
  possibleDuplicate?: boolean;
  /** Whether the entity-selection affordance is available on this surface. */
  selectable?: boolean;
  isSelected?: boolean;
  isSelectionDisabled?: boolean;
  onSelectionChange?: (isSelected: boolean) => void;
  /**
   * The frame at the model's art CUE, when the host resolved one — the poster for art that
   * stands for a moment inside a longer file (an interview nine minutes into a programme).
   * A prop, not a read: this card is deliberately renderable without a `QueryClient`. See
   * `useCuedPosterResolver`.
   */
  cuedPosterUrl?: string | null;
  /**
   * Open the entity. Receives the react-aria PressEvent so a virtualized grid can wire its
   * modifier-aware press handler straight through. The surface owns navigation.
   */
  onPress?: (e: PressEvent) => void;
  /**
   * Resolved actions for the bar (`useEntityCardActions().getActions`). Omitted → no bar,
   * which is what an embedded/read-only grid wants.
   */
  actions?: GenericCardAction<EntityCardModel>[];
  className?: string;
  'data-testid'?: string;
}

export function PresentationCard({
  model,
  identity,
  aspectRatio = ENTITY_CARD_ASPECT,
  thumbnailScale = 'fit',
  showMetadata = true,
  hideEmptyMetadataFields = false,
  showTypeChip = true,
  possibleDuplicate = false,
  selectable = false,
  isSelected = false,
  isSelectionDisabled = false,
  onSelectionChange,
  cuedPosterUrl = null,
  onPress,
  actions = [],
  className,
  'data-testid': testId = 'entity-presentation-card',
}: PresentationCardProps) {
  const { t } = useI18n(['entities', 'assets']);
  const contain = thumbnailScale === 'fit';
  const visibleColumns = hideEmptyMetadataFields
    ? model.columns.filter((column) => column.value !== null)
    : model.columns;

  return (
    <CardRoot
      // The accessible name is title + type, because a grid of cards read as a list of bare
      // titles gives a screen-reader user no way to tell an Episode from the Season above it —
      // which is exactly the distinction the tint conveys visually.
      aria-label={`${model.title}, ${identity.label}`}
      onPress={onPress}
      isSelected={isSelected}
      fillHeight={false}
      className={clsx('self-start', className)}
      data-testid={testId}
    >
      {/* `data-entity-type` is the hook the visibly-different test reads: it is the only
          thing on this card that varies by type WITHOUT varying by content. */}
      <div data-entity-type={model.typeSlug} className="flex min-w-0 flex-col">
        {/* Edge-to-edge media in a FIXED asset-card box. `letterboxSrc` fills the
            contain-bands with a blurred copy of the same image, so a letterboxed thumbnail
            reads as framed rather than as a rendering gap — the asset card's
            `thumbnailScale: 'fit'` treatment. Only IMAGE art letterboxes: the typed
            renderers (video/audio) paint their own full-box background. */}
        <CardMedia
          aspectRatio={aspectRatio}
          letterboxSrc={
            contain && model.art.kind === 'image' ? (model.thumbnail ?? undefined) : undefined
          }
        >
          {/* Dispatched by art KIND (model.art): image → KeyArt (thumbnail/monogram),
              video/audio → the shared card media registry, arming the same pooled
              stamp player asset cards use over the primary asset's poster. */}
          <EntityCardMedia
            model={model}
            contain={contain}
            cuedPosterUrl={cuedPosterUrl}
            data-testid={`${testId}-media`}
          />
          <CardOverlay />
          {selectable && onSelectionChange && (
            <CardSelectionCheckbox
              name={model.title}
              isSelected={isSelected}
              isDisabled={isSelectionDisabled}
              onChange={onSelectionChange}
            />
          )}
          {/* THE type badge — the asset card's `overlay-center` slot, same classes.
              `pointer-events-none` so it can never intercept the press that opens the
              entity.

              The chip sits on an OPAQUE `--card-badge-background` pill, and that is a
              correctness requirement rather than styling. `EntityTypeChip` paints
              `text-text` over the identity tint at α=.28, and the pair is only guaranteed
              to clear 4.5:1 because `config/__tests__/contrast-audit.test.ts` measures it
              composited over the resolved theme SURFACE tier. Over media there is no
              surface — the backdrop is whatever the photo happens to be — so a bare chip
              on a pale thumbnail is white-on-washed-teal and the gate's guarantee simply
              does not apply to it. Backing it with the token the asset card's own badges
              use restores the opaque theme colour the measurement assumes. The icon and
              ring keep the hue, so the per-type difference survives intact. */}
          {showTypeChip && (
            <div className="pointer-events-none absolute left-10 right-10 top-2 z-10 flex justify-center">
              <span
                className="inline-flex rounded-md backdrop-blur-sm"
                style={{ background: tokenVar(CARD_TOKENS.badgeBackground) }}
                data-slot="entity-type-chip-backing"
              >
                <EntityTypeChip identity={identity} size="sm" data-testid={`${testId}-type-chip`} />
              </span>
            </div>
          )}
        </CardMedia>

        {/* Metadata, in the asset card's register: title then label/value rows. Absent
            entirely — not hidden — when Appearance turns it off, so it leaves the focus
            order and the card collapses to media + actions.

            Intrinsic height is deliberate: subtitle and summary rows are optional,
            so reserving their worst-case capacity made sparse cards look unfinished.
            The surrounding grid measures each rendered row, and this card opts out
            of the shared shell's fill-height behavior so a taller sibling does not
            reintroduce the same empty tail. */}
        {showMetadata && (
          <div
            className="flex min-w-0 flex-col gap-1 p-2.5"
            data-slot="card-metadata"
            data-testid={`${testId}-metadata`}
          >
            <div className="flex min-w-0 items-start justify-between gap-2">
              {/*
                Up to two lines. Interview titles are sentences, and one-line truncation
                removed the part that distinguishes them. A short title now stays one line
                so the card follows its actual content instead of reserving an empty second.
                `title` still exposes the complete value when either line clamps.
              */}
              <h3
                data-testid={`${testId}-title`}
                title={model.title}
                className="line-clamp-2 min-w-0 text-sm font-medium leading-5 text-card-metadata-value"
              >
                {model.title}
              </h3>
              {/* Beside the title, not on the media: it qualifies the NAME rather than the
                image. Absent for every type with no identity model, which leaves those
                cards exactly as they were. */}
              {model.verification !== null && (
                <Badge
                  variant={model.verification.variant}
                  data-testid={`${testId}-verification`}
                  className="shrink-0"
                >
                  {model.verification.text}
                </Badge>
              )}
              {/* Live or final: it qualifies the interview's CONTENT — whether
                what the card says can still change — so it sits with the title too. */}
              <AnalysisStatusBadge
                info={model.analysisStatus}
                data-testid={`${testId}-analysis-status`}
              />
            </div>

            {possibleDuplicate && (
              <Badge variant="warning" className="w-fit" data-testid={`${testId}-same-name-cue`}>
                {t('entities:CARD.SAME_NAME_LOADED')}
              </Badge>
            )}

            {/* Rendered only when there IS one. `model.subtitle` is `null` rather than `''`
              precisely so this is an absent element and not an empty line. */}
            {model.subtitle !== null && (
              <p
                data-testid={`${testId}-subtitle`}
                className="min-w-0 truncate text-xs text-card-metadata-label"
              >
                {model.subtitle}
              </p>
            )}

            {/* The description: an interview's summary, a person's one-line bio. Four lines
              then an ellipsis, so one long summary cannot make its row of the grid tower
              over its siblings; the full text stays in `title` and on the entity page. The
              sr-only label names it for a screen reader, which hears no visual register. */}
            {model.description ? (
              <p
                data-testid={`${testId}-description`}
                title={model.description}
                className="line-clamp-4 min-w-0 break-words text-xs leading-4 text-card-metadata-label"
              >
                <span className="sr-only">{t('entities:CARD.DESCRIPTION')}: </span>
                {model.description}
              </p>
            ) : null}

            {visibleColumns.length > 0 && (
              <dl data-testid={`${testId}-columns`} className="flex min-w-0 flex-col gap-1">
                {visibleColumns.map((column) => (
                  <div
                    key={column.id}
                    className="flex min-w-0 items-baseline gap-1.5 text-xs"
                    data-field={column.id}
                    data-testid={`${testId}-column-${column.id}`}
                    data-column-empty={column.value === null ? 'true' : undefined}
                  >
                    {/* A `<dl>` in the asset card's VISUAL register, which is the one place
                      this card deliberately does more than copy it: the rows look exactly
                      like `CardMetadata`'s label/value pairs (same tokens, same flex
                      baseline row), but a summary column IS a term/value pair and the
                      elements say so. Flex on the wrapper makes `<dt>`/`<dd>` lay out
                      identically to the spans they replace, so the semantics cost no
                      pixels. `<div>` wrappers inside a `<dl>` are valid HTML5. */}
                    <dt className="shrink-0 text-card-metadata-label">{column.label}</dt>
                    {column.value === null ? (
                      <dd className="min-w-0 truncate text-card-metadata-label">
                        {/* A dash is not a value, and a screen reader announcing "em dash"
                          is worse than one announcing the field is empty. `sr-only` text
                          + `aria-hidden` on the glyph. */}
                        <span className="sr-only">
                          {t('CARD.COLUMN_EMPTY', { field: column.label })}
                        </span>
                        <span aria-hidden="true">{NO_VALUE}</span>
                      </dd>
                    ) : (
                      <dd className="min-w-0 truncate text-card-metadata-value">{column.value}</dd>
                    )}
                  </div>
                ))}
              </dl>
            )}
          </div>
        )}
        {/* Actions belong below the media, matching full vertical asset cards. Player
            chrome owns the media rectangle (mute at top-right and progress/time along the
            bottom), while the top-left remains available for future selection. Keeping the
            bar always visible makes its intrinsic height stable for row measurement. */}
        {actions.length > 0 && (
          <CardActionBar data={model} actions={actions} alwaysVisible className="mt-auto" />
        )}
      </div>
    </CardRoot>
  );
}
