/**
 * CardThumbnail — a `/media/thumb/*` image that falls back to a placeholder
 * when the object cannot be loaded.
 *
 * Every card media renderer (image, video poster, document, model) shows a
 * thumbnail `<img>` when the asset carries one and a type icon when it does not.
 * The `<img>` itself had no failure path, so a `thumbnailPath` that resolves to
 * bytes the media plane will not serve — a stale search-index document, a
 * derivation that never produced the object, deleted derived bytes — rendered
 * the browser's broken-image glyph permanently. The plane answers such a read
 * with **403** (CloudFront OAC → S3 `GetObject` on a missing key, with no
 * `s3:ListBucket` for the OAC principal, is AccessDenied, not NotFound), which
 * is exactly the "random broken thumbnail" seen on the dashboard.
 *
 * On load failure this swaps to the same placeholder the renderer already shows
 * for an absent thumbnail, so a dead path degrades to the type icon instead of a
 * broken image.
 *
 * COOPERATION WITH THE MEDIA SESSION
 * ----------------------------------
 * `useMediaSession` ({@link module:shared/api/mediaSession}) heals the first-render
 * race where an `<img>` requests `/media/*` before the tenant signed cookies land:
 * it resets `img.src` once per element to re-request under the cookies. That retry
 * only works while the element is still a `/media/*` `<img>` in the DOM. So this
 * component must NOT hide the image on the first error, or it would defeat the
 * legitimate cold-load heal. It keeps the `<img>` mounted through the first error
 * and only falls back after a subsequent failure — by which point the session's
 * one retry has been spent and the path is genuinely dead.
 *
 * @module cards/media/renderers/CardThumbnail
 */

import { useRef, useState, type ReactNode } from 'react';

export interface CardThumbnailProps {
  /** The `/media/thumb/*` URL. */
  src: string;
  /** Optional responsive ladder (`srcset`). */
  srcSet?: string;
  /** `sizes` attribute, paired with `srcSet`. */
  sizes?: string;
  alt: string;
  className?: string;
  /** `object-fit` for the image. */
  objectFit: 'contain' | 'cover';
  /** Rendered instead of the image once the source is judged unloadable. */
  fallback: ReactNode;
}

/**
 * Number of `error` events tolerated before falling back to the placeholder.
 *
 * The media-session heal resets `img.src` once to retry under freshly-minted
 * cookies. Allowing two errors lets that single retry complete: a thumbnail that
 * only failed because the cookies had not arrived yet loads on the retry and never
 * reaches the fallback, while one that is genuinely unservable (403/404) exhausts
 * the retry and then degrades to the icon.
 */
const MAX_ERRORS_BEFORE_FALLBACK = 2;

function ThumbnailImage({
  src,
  srcSet,
  sizes,
  alt,
  className,
  objectFit,
  fallback,
}: CardThumbnailProps) {
  const [failed, setFailed] = useState(false);
  const errorCount = useRef(0);

  if (failed) return <>{fallback}</>;

  return (
    <img
      src={src}
      srcSet={srcSet}
      sizes={sizes}
      alt={alt}
      className={className}
      style={{ objectFit }}
      loading="lazy"
      decoding="async"
      draggable={false}
      onError={() => {
        errorCount.current += 1;
        if (errorCount.current >= MAX_ERRORS_BEFORE_FALLBACK) setFailed(true);
      }}
    />
  );
}

/**
 * The inner component is keyed on `src` so a new source remounts it with fresh
 * failure state. Virtualized grids reuse DOM nodes across assets; without the
 * remount a recycled tile would inherit the previous asset's dead-thumbnail
 * verdict. The `key` reset is React's supported mechanism for this, and avoids
 * both a state-resetting effect (runs a frame late, flashes the stale verdict)
 * and reading/writing a ref during render.
 */
export function CardThumbnail(props: CardThumbnailProps) {
  return <ThumbnailImage key={props.src} {...props} />;
}
