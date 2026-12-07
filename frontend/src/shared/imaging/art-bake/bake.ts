/**
 * art-bake — turn a source image + a crop rect into the bytes we store.
 *
 * Cropping happens HERE, in the browser, and the cropped bytes are what get
 * uploaded. Three things follow from that, and all three are the reason it is
 * done this way rather than storing a rect and rendering server-side:
 *
 * 1. **The stored object is exactly what renders.** The server never re-derives
 *    the image, so the content hash it addresses the object by is meaningful and
 *    an API Lambda needs no imaging library.
 * 2. **Metadata is gone by construction.** A canvas re-encode carries no EXIF,
 *    so a phone photo's GPS coordinates cannot reach a bucket every member of the
 *    tenant can read. The backend additionally *rejects* bytes that still carry an
 *    EXIF/XMP block — bytes that do did not come through here, and the client is
 *    not a trust boundary.
 * 3. **The upload is small.** Clamping the long edge and encoding WebP keeps a
 *    2 MiB server cap comfortable, which is what lets the bytes ride inline in a
 *    JSON body instead of needing a presign round trip.
 *
 * The rect is kept alongside as provenance so a later re-crop can open with the
 * previous framing — nothing renders it.
 */

import { logger } from '@/utils/logger';
import type { PixelRect } from '../crop-select/rect';

/** Long edge of the stored image. A poster never needs more with CSS sizing. */
export const MAX_LONG_EDGE_PX = 2048;

/** WebP quality. 82 is visually lossless for photographic art at this size. */
export const WEBP_QUALITY = 0.82;

/**
 * Server-side cap (`display_art.MAX_BYTES`). Checked here so an oversize bake is
 * reported in the UI rather than as a 400 from a request we knew would fail.
 */
export const MAX_ART_BYTES = 2 * 1024 * 1024;

/** Server-side floor (`display_art.MIN_DIMENSION`). */
export const MIN_ART_EDGE_PX = 200;

export interface BakedArt {
  /** Base64 (no data-URI prefix) — the `imageBase64` field of the write body. */
  imageBase64: string;
  /** What we actually produced; `image/webp` unless the browser refused. */
  contentType: string;
  width: number;
  height: number;
  sizeBytes: number;
  /** The master-pixel rect the crop came from, for provenance. */
  crop: PixelRect;
}

export class ArtBakeError extends Error {
  constructor(
    message: string,
    /** i18n key the caller should render, so this stays presentation-agnostic. */
    readonly i18nKey: string
  ) {
    super(message);
    this.name = 'ArtBakeError';
  }
}

/**
 * Load an image from a URL or File into something a canvas can draw.
 *
 * `crossOrigin` is deliberately NOT set. Every source we crop is same-origin —
 * `/media/*` shares the app's CloudFront domain, and a File is a blob URL — so
 * the canvas is untainted without CORS. Setting it would make same-origin loads
 * *fail* on a distribution that does not answer with the matching header.
 */
async function loadImage(source: string | File): Promise<HTMLImageElement> {
  const url = typeof source === 'string' ? source : URL.createObjectURL(source);
  try {
    return await new Promise<HTMLImageElement>((resolve, reject) => {
      const image = new Image();
      image.decoding = 'sync';
      image.onload = () => resolve(image);
      image.onerror = () =>
        reject(new ArtBakeError(`could not load image: ${url}`, 'ART.ERRORS.LOAD_FAILED'));
      image.src = url;
    });
  } finally {
    if (typeof source !== 'string') URL.revokeObjectURL(url);
  }
}

/**
 * Scale a crop down so its long edge fits {@link MAX_LONG_EDGE_PX}.
 *
 * Never scales UP: enlarging a small crop would add bytes and no detail, and the
 * result would still be soft. A crop below {@link MIN_ART_EDGE_PX} is rejected
 * rather than upscaled, because the server refuses it anyway and a local error is
 * a better experience than a round trip.
 */
export function targetSize(rect: PixelRect): { width: number; height: number } {
  const longEdge = Math.max(rect.width, rect.height);
  const scale = longEdge > MAX_LONG_EDGE_PX ? MAX_LONG_EDGE_PX / longEdge : 1;
  return {
    width: Math.max(1, Math.round(rect.width * scale)),
    height: Math.max(1, Math.round(rect.height * scale)),
  };
}

function toBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  // Chunked rather than one spread: `String.fromCharCode(...bytes)` blows the
  // argument limit somewhere around a few hundred KB, which a 2 MiB image
  // comfortably exceeds — and it does so as a RangeError at runtime, on exactly
  // the large images most likely to be chosen as art.
  const chunk = 0x8000;
  let binary = '';
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

async function encode(canvas: HTMLCanvasElement): Promise<{ blob: Blob; contentType: string }> {
  const attempt = (type: string): Promise<Blob | null> =>
    new Promise((resolve) => canvas.toBlob(resolve, type, WEBP_QUALITY));

  const webp = await attempt('image/webp');
  // A browser that cannot encode WebP returns a PNG blob with `type` unchanged
  // from the request in some engines and set to `image/png` in others — so trust
  // the blob's own type rather than what we asked for. The backend accepts JPEG,
  // PNG, WebP and AVIF, so any of these is storable; what must not happen is
  // claiming `image/webp` for bytes that are not, since the server sniffs the
  // bytes and would reject the mismatch.
  if (webp && webp.type === 'image/webp') return { blob: webp, contentType: 'image/webp' };

  const jpeg = await attempt('image/jpeg');
  if (jpeg) return { blob: jpeg, contentType: jpeg.type || 'image/jpeg' };
  if (webp) return { blob: webp, contentType: webp.type || 'image/png' };
  throw new ArtBakeError('canvas produced no image', 'ART.ERRORS.ENCODE_FAILED');
}

/**
 * Crop, resize and encode — the whole client half of an art write.
 *
 * @param source A same-origin image URL (typically `/media/proxy/*` or
 *   `/media/display/*`) or a `File` the user just picked.
 * @param rect The crop in the SOURCE image's pixel space, as `CropSelect`
 *   reports it.
 */
export async function bakeArt(source: string | File, rect: PixelRect): Promise<BakedArt> {
  const image = await loadImage(source);

  // Clamp to the loaded image. `CropSelect` already clamps to the master bounds,
  // but the master dimensions it was told about can disagree with the derivative
  // actually loaded here — and an out-of-bounds drawImage silently yields
  // transparent pixels rather than an error.
  const sourceRect: PixelRect = {
    x: Math.max(0, Math.min(rect.x, image.naturalWidth - 1)),
    y: Math.max(0, Math.min(rect.y, image.naturalHeight - 1)),
    width: Math.max(1, Math.min(rect.width, image.naturalWidth - Math.max(0, rect.x))),
    height: Math.max(1, Math.min(rect.height, image.naturalHeight - Math.max(0, rect.y))),
  };

  const { width, height } = targetSize(sourceRect);
  if (width < MIN_ART_EDGE_PX || height < MIN_ART_EDGE_PX) {
    throw new ArtBakeError(
      `crop is ${width}x${height}; art must be at least ${MIN_ART_EDGE_PX}px on both edges`,
      'ART.ERRORS.TOO_SMALL'
    );
  }

  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext('2d');
  if (!context) throw new ArtBakeError('no 2d context', 'ART.ERRORS.ENCODE_FAILED');
  context.imageSmoothingQuality = 'high';
  context.drawImage(
    image,
    sourceRect.x,
    sourceRect.y,
    sourceRect.width,
    sourceRect.height,
    0,
    0,
    width,
    height
  );

  const { blob, contentType } = await encode(canvas);
  if (blob.size > MAX_ART_BYTES) {
    throw new ArtBakeError(
      `baked art is ${blob.size} bytes, over the ${MAX_ART_BYTES} limit`,
      'ART.ERRORS.TOO_LARGE'
    );
  }

  const imageBase64 = toBase64(await blob.arrayBuffer());
  logger.debug('[art-bake] baked presentation art', {
    contentType,
    width,
    height,
    sizeBytes: blob.size,
  });

  return { imageBase64, contentType, width, height, sizeBytes: blob.size, crop: sourceRect };
}
