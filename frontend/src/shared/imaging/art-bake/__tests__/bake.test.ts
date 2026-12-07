/**
 * art-bake — the client half of a presentation-art write.
 *
 * ## Why this stubs the canvas
 *
 * The suite runs under **jsdom**, which implements no 2D context and no
 * `toBlob` — a real encode is not available here. Rather than skip the module,
 * the canvas is replaced with a recording stub, which is the right split anyway:
 * the actual pixel encoding is the browser's job, and what belongs under test is
 * OUR logic around it.
 *
 * So these assert the things a wrong implementation would get wrong:
 *
 * * the source rect passed to `drawImage` — the crop, and its clamping to the
 *   loaded image, where an out-of-bounds read silently yields transparent pixels
 *   instead of an error;
 * * the destination size — the long-edge clamp that makes the server's 2 MiB cap
 *   reachable by construction, and the refusal to upscale;
 * * base64 with no data-URI prefix, because the field is `imageBase64` and the
 *   server decodes it strictly;
 * * the failure paths, each carrying a translatable key rather than an English
 *   string a component would have to render raw.
 *
 * What is NOT covered here is that the encoded bytes are a valid WebP. That is
 * asserted server-side by the magic-byte sniff in `shared_utilities.display_art`,
 * which refuses anything that is not one of the four accepted formats.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ArtBakeError, bakeArt, MAX_LONG_EDGE_PX, MIN_ART_EDGE_PX, targetSize } from '../bake';
import { ART_SLOTS, SLOT_ASPECT, SLOT_ASPECT_LABEL } from '../slots';

/** What the stub recorded from the last bake. */
interface Recorded {
  drawArgs: number[];
  canvasWidth: number;
  canvasHeight: number;
  requestedTypes: string[];
}

let recorded: Recorded;
/** Natural size the stubbed `Image` reports, and whether it loads at all. */
let naturalSize: { width: number; height: number } | null;
/** Types the stubbed `toBlob` is willing to produce. */
let encodableTypes: string[];

const originalImage = globalThis.Image;

function installStubs() {
  recorded = { drawArgs: [], canvasWidth: 0, canvasHeight: 0, requestedTypes: [] };

  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
    this: HTMLCanvasElement
  ) {
    return {
      imageSmoothingQuality: 'low',
      drawImage: (_image: unknown, ...args: number[]) => {
        recorded.drawArgs = args;
        recorded.canvasWidth = this.width;
        recorded.canvasHeight = this.height;
      },
    } as unknown as CanvasRenderingContext2D;
  });

  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback, type) => {
    const requested = type ?? 'image/png';
    recorded.requestedTypes.push(requested);
    if (!encodableTypes.includes(requested)) {
      callback(null);
      return;
    }
    // Non-trivial content so `sizeBytes` and the base64 shape mean something.
    // jsdom's Blob has no `arrayBuffer()` (browsers have had it since 2019), so
    // the stub supplies one rather than the module working around a gap that only
    // exists in the test environment.
    const bytes = new Uint8Array([0x52, 0x49, 0x46, 0x46, 1, 2, 3, 4]);
    const blob = new Blob([bytes], { type: requested });
    if (typeof blob.arrayBuffer !== 'function') {
      Object.defineProperty(blob, 'arrayBuffer', {
        value: () => Promise.resolve(bytes.buffer),
      });
    }
    callback(blob);
  });

  // A stubbed Image: jsdom never fires load for a src it cannot fetch, so the
  // real module would hang rather than resolve.
  class StubImage {
    decoding = 'auto';
    naturalWidth = 0;
    naturalHeight = 0;
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    set src(_value: string) {
      queueMicrotask(() => {
        if (naturalSize === null) {
          this.onerror?.();
          return;
        }
        this.naturalWidth = naturalSize.width;
        this.naturalHeight = naturalSize.height;
        this.onload?.();
      });
    }
  }
  globalThis.Image = StubImage as unknown as typeof Image;

  // jsdom has no createObjectURL, which the File path needs.
  if (!URL.createObjectURL) {
    URL.createObjectURL = vi.fn(() => 'blob:stub') as unknown as typeof URL.createObjectURL;
    URL.revokeObjectURL = vi.fn() as unknown as typeof URL.revokeObjectURL;
  }
}

beforeEach(() => {
  naturalSize = { width: 2000, height: 3000 };
  encodableTypes = ['image/webp'];
  installStubs();
});

afterEach(() => {
  vi.restoreAllMocks();
  globalThis.Image = originalImage;
});

const SOURCE = '/media/proxy/tenant/t1/assets/a-1/v1/proxy.webp';

describe('targetSize', () => {
  it('clamps the long edge', () => {
    expect(targetSize({ x: 0, y: 0, width: 4000, height: 3000 })).toEqual({
      width: MAX_LONG_EDGE_PX,
      height: 1536,
    });
  });

  it('clamps by the LONG edge whichever way round the crop is', () => {
    const portrait = targetSize({ x: 0, y: 0, width: 3000, height: 4000 });
    expect(portrait.height).toBe(MAX_LONG_EDGE_PX);
    expect(portrait.width).toBe(1536);
  });

  it('never upscales', () => {
    // Enlarging adds bytes and no detail, and the result is still soft.
    expect(targetSize({ x: 0, y: 0, width: 600, height: 900 })).toEqual({
      width: 600,
      height: 900,
    });
  });
});

describe('slot contract', () => {
  it('every slot has an aspect and a label', () => {
    for (const slot of ART_SLOTS) {
      expect(SLOT_ASPECT[slot]).toBeGreaterThan(0);
      expect(SLOT_ASPECT_LABEL[slot]).toMatch(/^\d+:\d+$/);
    }
  });

  it('the label and the ratio agree', () => {
    // Separate constants because the server echoes the LABEL and the cropper needs
    // the RATIO; a disagreement crops to one shape and reserves another, which
    // shows up as letterboxing rather than as an error.
    for (const slot of ART_SLOTS) {
      const [w, h] = SLOT_ASPECT_LABEL[slot].split(':').map(Number);
      expect(SLOT_ASPECT[slot]).toBeCloseTo(w / h, 5);
    }
  });
});

describe('bakeArt', () => {
  it('draws exactly the requested crop at the requested size', async () => {
    const baked = await bakeArt(SOURCE, { x: 100, y: 200, width: 800, height: 1200 });

    // drawImage(image, sx, sy, sw, sh, dx, dy, dw, dh)
    expect(recorded.drawArgs).toEqual([100, 200, 800, 1200, 0, 0, 800, 1200]);
    expect(recorded.canvasWidth).toBe(800);
    expect(recorded.canvasHeight).toBe(1200);
    expect(baked.width).toBe(800);
    expect(baked.height).toBe(1200);
  });

  it('clamps a crop that runs past the loaded image', async () => {
    // An out-of-bounds drawImage silently yields transparent pixels rather than an
    // error, so a rect measured against different master dimensions would
    // otherwise bake a partly blank poster.
    naturalSize = { width: 1000, height: 1000 };
    await bakeArt(SOURCE, { x: 600, y: 600, width: 600, height: 600 });

    const [sx, sy, sw, sh] = recorded.drawArgs;
    expect(sx + sw).toBeLessThanOrEqual(1000);
    expect(sy + sh).toBeLessThanOrEqual(1000);
    // Clamped, not refused: 400x400 of real pixels is still usable art.
    expect(sw).toBe(400);
    expect(sh).toBe(400);
  });

  it('downscales a large crop rather than storing it whole', async () => {
    naturalSize = { width: 4000, height: 4000 };
    const baked = await bakeArt(SOURCE, { x: 0, y: 0, width: 3000, height: 3000 });

    expect(Math.max(baked.width, baked.height)).toBe(MAX_LONG_EDGE_PX);
    // The SOURCE rect is untouched by the clamp — only the destination shrinks, so
    // the full chosen region is still what gets sampled.
    expect(recorded.drawArgs.slice(0, 4)).toEqual([0, 0, 3000, 3000]);
  });

  it('produces base64 with no data-URI prefix', async () => {
    const baked = await bakeArt(SOURCE, { x: 0, y: 0, width: 800, height: 1200 });

    // The field is `imageBase64` and the server decodes it with validate=True, so a
    // `data:image/webp;base64,` prefix would fail as "not valid base64".
    expect(baked.imageBase64).not.toContain('data:');
    expect(baked.imageBase64).not.toContain(',');
    expect(baked.imageBase64).toMatch(/^[A-Za-z0-9+/]+=*$/);
    expect(baked.sizeBytes).toBeGreaterThan(0);
  });

  it('prefers WebP', async () => {
    const baked = await bakeArt(SOURCE, { x: 0, y: 0, width: 800, height: 1200 });
    expect(baked.contentType).toBe('image/webp');
    expect(recorded.requestedTypes[0]).toBe('image/webp');
  });

  it('falls back to JPEG when the browser cannot encode WebP', async () => {
    // Trusting the requested type would claim `image/webp` for bytes that are not,
    // and the server sniffs the bytes — so the mismatch would be a 400.
    encodableTypes = ['image/jpeg'];
    const baked = await bakeArt(SOURCE, { x: 0, y: 0, width: 800, height: 1200 });
    expect(baked.contentType).toBe('image/jpeg');
  });

  it('returns the clamped crop rect as provenance', async () => {
    const rect = { x: 10, y: 20, width: 800, height: 1200 };
    const baked = await bakeArt(SOURCE, rect);
    expect(baked.crop).toEqual(rect);
  });

  it('refuses a crop below the server-side floor, with a translatable key', async () => {
    const tiny = MIN_ART_EDGE_PX - 50;
    naturalSize = { width: 400, height: 400 };

    await expect(bakeArt(SOURCE, { x: 0, y: 0, width: tiny, height: tiny })).rejects.toMatchObject({
      name: 'ArtBakeError',
      // The dialog renders this key, so the failure is translatable rather than an
      // English string baked into a component.
      i18nKey: 'ART.ERRORS.TOO_SMALL',
    });
  });

  it('reports an unloadable source as a load failure', async () => {
    naturalSize = null;
    await expect(
      bakeArt('/media/display/tenant/t1/entity/nope.webp', {
        x: 0,
        y: 0,
        width: 800,
        height: 1200,
      })
    ).rejects.toMatchObject({ name: 'ArtBakeError', i18nKey: 'ART.ERRORS.LOAD_FAILED' });
  });

  it('reports a browser that can encode nothing as an encode failure', async () => {
    encodableTypes = [];
    await expect(bakeArt(SOURCE, { x: 0, y: 0, width: 800, height: 1200 })).rejects.toMatchObject({
      name: 'ArtBakeError',
      i18nKey: 'ART.ERRORS.ENCODE_FAILED',
    });
  });

  it('every failure is an ArtBakeError, so the dialog has one case to handle', async () => {
    naturalSize = null;
    const error = await bakeArt(SOURCE, { x: 0, y: 0, width: 800, height: 1200 }).catch((e) => e);
    expect(error).toBeInstanceOf(ArtBakeError);
    expect(error.i18nKey).toMatch(/^ART\.ERRORS\./);
  });

  it('bakes from a File, not only a URL', async () => {
    // The upload path hands a File straight through; the object URL it needs is
    // created and revoked internally.
    const file = new File([new Uint8Array([1, 2, 3])], 'poster.png', { type: 'image/png' });
    const baked = await bakeArt(file, { x: 0, y: 0, width: 800, height: 1200 });
    expect(baked.width).toBe(800);
  });
});
