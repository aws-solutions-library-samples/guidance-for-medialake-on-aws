/**
 * `KeyArt` — the header's identity image, and its floor.
 *
 * Three states, and the third is the one that matters:
 *
 * 1. a resolved thumbnail URL renders as an `<img>`;
 * 2. an `<img>` that FAILS to load falls back to the monogram — not to a broken
 *    image glyph. A URL change resets it, so a later successful binding is not
 *    permanently poisoned by an earlier 404 — and a `/media/*` path gets ONE retry
 *    behind the media-session cookies first (see "The sign-in race" below);
 * 3. no URL at all renders the monogram: initials over a type-tinted gradient
 *    (`identityGradientStyle`, derived from the same gated hue the identity chip
 *    uses, so the two agree by construction). Never a broken image, never an
 *    empty box.
 *
 * ## The sign-in race
 *
 * Right after sign-in, the first render requests every `/media/*` image before
 * `POST media/access-session` has set the signed cookies, and each one answers 403.
 * `useMediaSession` heals that by reloading the failed `<img>` elements once the
 * cookies land — but only elements still in the DOM. Falling back on the FIRST
 * error unmounted the `<img>` before the heal could reach it, so every card and
 * header showed initials until a manual reload (measured on a test deployment: the cards'
 * blurred backdrops, which have no error handler, healed; the photos in front of
 * them did not).
 *
 * So a `/media/*` failure shows the monogram only WHILE waiting for the session
 * (`whenMediaSessionReady`, bounded), then retries once as a fresh element. A second
 * failure is real — a missing object — and stays on the monogram. Any other URL has
 * no such race and falls back at once.
 *
 * ## The change chip, and the two keys it needs
 *
 * "✎ Change key art" reveals on hover AND `focus-within` — keyboard parity, since a
 * hover-only affordance is unreachable by keyboard. It sits **top-right**: DESIGN
 * corrects the mock here, because the bottom corners are reserved by the pill
 * standard (`morepill` bottom-left, `vpill` bottom-right) and a third thing down
 * there would collide with a metadata card's own chips.
 *
 * It renders only when BOTH keys turn (`canChangeKeyArt`): the author toggle
 * `header.keyArt` AND the caller's server-evaluated `update` capability. An absent
 * action key hides it, like every other affordance on this page.
 *
 * The asset picker opens through it (a platform side panel,
 * not a modal) via {@link onChangeKeyArt}.
 *
 * ## The third state: eligible-but-blocked
 *
 * Two things can make the chip ineligible even with both keys turned, and both
 * render it **disabled with a reason** ({@link changeDisabledReason}) rather than
 * opening a picker whose selection would be discarded or rejected:
 *
 * - the type's Presentation Block names no `thumbnailField`, or the type has no
 *   source schema to write that field into — there is nowhere to write, and no
 *   backend `thumbnail` field exists to invent one;
 * - the caller holds no `metadata_grants: write` on the type's schema namespace,
 *   which is the grant the write is actually enforced by. Gating on anything else
 *   enables the chip exactly for the callers guaranteed to 403 (found
 *   in review).
 *
 * Disabled-with-reason is the platform pattern for an eligibility problem; HIDDEN
 * is for a wholly-lacked capability, which is what `canChange: false` already
 * covers.
 */

import { useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { Pencil } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { isSignedMediaSrc, whenMediaRetryIsWorthIt } from '@/shared/api/mediaSession';
import { MediaRenderer } from '@/shared/components/cards/media/MediaRenderer';
import { ArtCredit, type ArtAttribution } from '@/shared/imaging/art-credit';
import { StaticMapArt } from '../components/StaticMapArt';
import { playableArtData, type EntityCardArt } from '../model/entityCard';
import { identityGradientStyle } from './identity';

interface KeyArtProps {
  /**
   * A player the CALLER owns, drawn in the art's frame instead of the pooled card
   * preview — the feature-size header's own player (`FeatureMediaPlayer`). The frame,
   * the tint and the change chip stay; only the media inside is replaced.
   */
  media?: ReactNode;
  /** Resolved image URL, or `null` for the monogram. */
  src: string | null;
  /** Initials for the monogram. */
  monogram: string;
  /** The entity type slug — drives the gradient's hue. */
  slug: string;
  /** Alt text: the entity's resolved title. */
  title: string;
  /**
   * Typed art (`entityCardArt`). When PLAYABLE (`video`/`audio` with an asset
   * id) the fill becomes the shared card media registry — the primary asset's
   * poster with the pooled inline player armed over it — instead of the plain
   * `<img>`; the frame, gradient and the "✎ Change key art" chip are untouched
   * (the chip overlays at `z-10`, above the player). Omitted or non-playable →
   * the three image/monogram states exactly as always. `map` art renders the
   * static basemap of the entity's coordinates — but ONLY the header passes it,
   * and only for the curator's explicit `MAP_KEY_ART` choice: the card's
   * imageless-location default is dispatched by `EntityCardMedia` before this
   * component is reached, and the detail page otherwise leaves the map to the
   * real interactive `MapTile` beside this component.
   */
  art?: EntityCardArt;
  /**
   * Credit for a licensed image (presentation-art).
   *
   * Rendered as a small reachable affordance over the art, because a CC BY image
   * may only be used if the creator, licence and source are credited somewhere a
   * viewer can get to. Absent for a user's own upload or a public-domain image,
   * and `ArtCredit` renders nothing at all in that case.
   */
  attribution?: ArtAttribution | null;
  /** Tailwind aspect class from `keyArtAspectClass(header)`. */
  aspectClass: string;
  /**
   * Drop the framed treatment (rounded corners + border) and fill the parent.
   *
   * For composition INSIDE another frame — the entity card's `CardMedia` box
   * already owns the corner radius and the aspect lock, so the framed default
   * would paint a rounded border inside a clipped box. The three-state
   * image→monogram fallback is exactly the same; only the shell differs.
   */
  frameless?: boolean;
  /**
   * How the image fills its box. `cover` (default) crops to fill — right for the
   * detail header, whose key art is chosen deliberately and sized generously.
   * `contain` scales the WHOLE image in, letterboxing the remainder, which is what
   * a card wants: a grid of thumbnails cropped to a fixed ratio shows an arbitrary
   * slice of each one, so a wide still becomes a detail of its own middle.
   *
   * The letterbox bands are not left empty — `CardMedia` paints a blurred, scaled
   * copy of the same image behind them (`letterboxSrc`), which is the treatment
   * asset cards already use at `thumbnailScale: 'fit'`.
   */
  imageFit?: 'cover' | 'contain';
  /**
   * The frame at this art's CUE, when the host resolved one — the poster for art that
   * stands for a moment inside a longer file.
   *
   * An interview nine minutes into a programme used to show the programme's opening shot,
   * which is a picture of someone else's story, and every interview out of one programme
   * showed the SAME one. The frame comes from the asset's filmstrip (no new pipeline
   * output) and it is the second the player opens on once it arms, so the still and the
   * playhead agree.
   *
   * A PROP rather than a read in here: this component renders inside the entity card, which
   * is deliberately usable without a `QueryClient`. `useCuedPosterResolver` is the host's
   * side, and it resolves one filmstrip per distinct asset for a whole page.
   */
  cuedPosterUrl?: string | null;
  /** Whether the "✎ Change key art" chip renders (the two-key rule). */
  canChange: boolean;
  /**
   * Non-null renders the chip DISABLED and appends this reason as its accessible
   * description — the eligible-but-unconfigured state. See the module doc.
   */
  changeDisabledReason?: string | null;
  /**
   * Opens the platform asset-picker side panel.
   *
   * Optional and paired with {@link changeDisabledReason}: a caller that has no
   * write target passes neither a handler nor an enabled chip, so there is no
   * "enabled chip with nothing behind it" state to fall back FROM. The original
   * `logger.info` seam lived here for exactly that state and was unreachable the
   * moment both callers started supplying the handler — removed rather than kept
   * as decoration.
   */
  onChangeKeyArt?: () => void;
  /** `md` for the rail card, `sm` for the stacked header's 190px photo. */
  size?: 'sm' | 'md';
  className?: string;
  'data-testid'?: string;
}

/**
 * Where one image source is in its load lifecycle, when it has failed at least once.
 *
 * - `waiting`: a `/media/*` read failed; the monogram shows while the media session
 *   settles, then the image is retried once;
 * - `retrying`: that one retry is in flight, as a NEW `<img>` element;
 * - `failed`: nothing left to try — the monogram, until the source changes.
 *
 * Keyed by `src`, so a new URL starts from a clean slate.
 */
type ImageLoadState = { src: string; phase: 'waiting' | 'retrying' | 'failed' };

/** The entity type whose art is a portrait: cropped from the top, not the middle. */
const isPerson = (slug: string): boolean => slug === 'person';

export function KeyArt({
  media,
  src,
  monogram,
  slug,
  title,
  art,
  attribution,
  cuedPosterUrl = null,
  aspectClass,
  frameless = false,
  imageFit = 'cover',
  canChange,
  changeDisabledReason = null,
  onChangeKeyArt,
  size = 'md',
  className,
  'data-testid': testId = 'entity-view-key-art',
}: KeyArtProps) {
  const { t } = useI18n('entities');
  // Keyed by `src` so a new URL gets a fresh chance to load. Without the reset a
  // once-broken binding would show the monogram forever.
  const [load, setLoad] = useState<ImageLoadState | null>(null);
  // The cued frame wins over the asset's own thumbnail when the caller resolved one;
  // see `cuedPosterUrl`.
  const posterSrc = cuedPosterUrl ?? src;
  const loadPhase = load !== null && load.src === posterSrc ? load.phase : null;
  const playable = art ? playableArtData(art, title, posterSrc) : null;
  // The curator's explicit map choice (`useHeaderModel`). Cards never pass `art`
  // here — `EntityCardMedia` dispatches their map itself — so this arm is the
  // detail header's, where a QueryClient is always mounted.
  const mapArt =
    art?.kind === 'map' && art.coordinates
      ? { coordinates: art.coordinates, extent: art.extent ?? null }
      : null;
  const showImage =
    playable === null &&
    mapArt === null &&
    posterSrc !== null &&
    loadPhase !== 'waiting' &&
    loadPhase !== 'failed';

  const onImageError = (): void => {
    if (posterSrc === null) return;
    const failed = posterSrc;
    // Only a FIRST failure of a media-plane path can be the cookie race; a retry
    // that fails, or any other origin's image, is a real failure.
    if (loadPhase !== null || !isSignedMediaSrc(failed)) {
      setLoad({ src: failed, phase: 'failed' });
      return;
    }
    setLoad({ src: failed, phase: 'waiting' });
    // Bounded: resolves on the mint, on a 503 "no media plane here", or on timeout,
    // so this can never park the monogram for good. The functional update drops the
    // retry if the source changed while we waited.
    void whenMediaRetryIsWorthIt().then(() =>
      setLoad((prev) =>
        prev !== null && prev.src === failed && prev.phase === 'waiting'
          ? { src: failed, phase: 'retrying' }
          : prev
      )
    );
  };

  const monogramNode = (
    <span
      data-testid={`${testId}-monogram`}
      // `text-text`, never the hue: the gradient is the tint and the initials
      // are the text on top of it, which is the pair the contrast gate measures.
      className={clsx(
        'absolute inset-0 flex items-center justify-center font-extrabold tracking-[0.04em] text-text',
        size === 'md' ? 'text-[52px]' : 'text-[34px]'
      )}
    >
      {monogram}
    </span>
  );

  return (
    <div
      data-testid={testId}
      data-key-art-state={
        media !== undefined
          ? 'player'
          : playable !== null
            ? 'media'
            : mapArt !== null
              ? 'map'
              : showImage
                ? 'image'
                : 'monogram'
      }
      className={clsx(
        'group relative overflow-hidden',
        frameless
          ? 'size-full'
          : ['rounded-[13px] border border-[var(--surface-border)]', aspectClass],
        className
      )}
      // The monogram's gradient is a tint of the type's gated hue. Applied even
      // behind an image so a transparent PNG still reads as this type.
      style={identityGradientStyle(slug)}
    >
      {media !== undefined ? (
        <div className="absolute inset-0" data-testid={`${testId}-player`}>
          {media}
        </div>
      ) : playable !== null ? (
        // The registry's poster + pooled player. `fill` matches the header's
        // cover treatment; the renderer stops pointer propagation itself.
        <div className="absolute inset-0" data-testid={`${testId}-media`}>
          <MediaRenderer
            data={playable}
            size={size === 'md' ? 'medium' : 'small'}
            thumbnailScale="fill"
            // The poster is the frame at this entity's own in point, so it is already the
            // right picture; the player mounts on hover/focus rather than on arrival.
            armOn="hover"
            // The feature-size hero keeps the asset page's player (default theme), opened
            // at this entity's in point with its range (an interview's span and parts)
            // marked in the scrubber. The box is 16:10 by default and 4:5 or 2:3 when the
            // header says so (`keyArtAspectClass`); the embedded player fills it, so its bar
            // is at the box bottom and only the picture letterboxes. A compact hero is
            // card-sized and uses the card player, whose bar is not hidden there.
            player={size === 'md' ? 'full' : undefined}
          />
        </div>
      ) : mapArt !== null ? (
        // Loading and failure both fall to the monogram — the same floor the card's
        // map art has, so the header can never show a broken image or an empty box.
        <div className="absolute inset-0" data-testid={`${testId}-map`}>
          <StaticMapArt
            lat={mapArt.coordinates.lat}
            lon={mapArt.coordinates.lon}
            extent={mapArt.extent}
            title={title}
            fallback={monogramNode}
            data-testid={`${testId}-map-art`}
          />
        </div>
      ) : showImage ? (
        <img
          // A new element for the retry: the one that failed may already have been
          // reloaded (and spent) by the media session's own heal.
          key={loadPhase === 'retrying' ? 'retry' : 'first'}
          src={posterSrc as string}
          alt={title}
          data-testid={`${testId}-image`}
          data-image-fit={imageFit}
          // A grid of these is the page's biggest request set, and the box is
          // aspect-locked either way — so deferring the ones below the fold costs no
          // layout and leaves the connection budget to what is on screen. `async`
          // decoding keeps a large still off the main thread during scroll.
          loading="lazy"
          decoding="async"
          // Never stretched: `object-cover` keeps the picture's own ratio and crops to the
          // box, `object-contain` letterboxes it. A person's picture is anchored at the
          // TOP centre, because a portrait or a face crop carries the face in its upper
          // half and a centred crop of a tall box cuts the forehead or the chin.
          className={clsx(
            'size-full',
            imageFit === 'contain'
              ? 'object-contain'
              : clsx('object-cover', isPerson(slug) && 'object-top')
          )}
          onError={onImageError}
        />
      ) : (
        monogramNode
      )}
      {canChange ? (
        // TOP-RIGHT: bottom corners are reserved for the `morepill` / `vpill`
        // standard. Hover OR focus-within, so it is keyboard-reachable.
        //
        // RAC `Button` at `variant="unstyled"`: the chip's
        // anatomy is a 9.5px glass pill that reveals itself, which none of the
        // primitive's variants or sizes describes, so the visual half stays local
        // while the press/aria/focus-ring half comes from the primitive.
        // `focus-visible:opacity-100` survives the swap because RAC renders a real
        // `<button>` — the pseudo-class and the parent's `:focus-within` both still
        // match.
        <Button
          variant="unstyled"
          data-testid={`${testId}-change`}
          isDisabled={changeDisabledReason !== null}
          // The reason is the accessible NAME, not a `title` tooltip. Two reasons:
          // the RAC `Button` primitive does not accept `title` at all, and a
          // disabled control whose only explanation is a hover tooltip is
          // unreachable to a screen reader — which is precisely what the
          // disabled-with-reason pattern exists to avoid.
          aria-label={
            changeDisabledReason !== null
              ? `${t('VIEW_RENDERER.CHANGE_KEY_ART')} — ${changeDisabledReason}`
              : undefined
          }
          onPress={onChangeKeyArt}
          className={clsx(
            'absolute right-2 top-2 z-10 inline-flex items-center gap-1 rounded-md px-1.5 py-1',
            'surface-elevated-backdrop text-[9.5px] font-extrabold text-text-secondary',
            'opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100',
            'focus-visible:opacity-100',
            // No opacity utility here: it would collide with the reveal above,
            // whose `opacity-0` → `opacity-100` pair is what makes the chip appear
            // at all. The disabled state reads from the cursor, the `disabled`
            // attribute and the reason in the accessible name.
            changeDisabledReason !== null && 'cursor-not-allowed'
          )}
        >
          <Pencil aria-hidden="true" className="size-3" />
          {t('VIEW_RENDERER.CHANGE_KEY_ART')}
        </Button>
      ) : null}
      {/* Over the art, inside the frame: the credit has to be reachable from the
          image it describes. Renders nothing when the art carries no attribution,
          which is the normal case for a user's own upload. */}
      {(media !== undefined || playable !== null || showImage) && (
        <ArtCredit attribution={attribution} />
      )}
    </div>
  );
}
