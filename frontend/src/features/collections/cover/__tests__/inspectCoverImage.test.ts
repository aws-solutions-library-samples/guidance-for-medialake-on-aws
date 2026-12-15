import { describe, expect, it } from 'vitest';
import { COVER_MAX_BYTES, inspectCoverImage } from '../inspectCoverImage';

const file = (type: string, size = 10, name = 'a.img') =>
  new File([new Uint8Array(size)], name, { type });
const size = (width: number, height: number) => async () => ({ width, height });

describe('inspectCoverImage', () => {
  it('refuses a type that is not a bitmap, SVG included', async () => {
    expect(await inspectCoverImage(file('image/svg+xml'), size(300, 300))).toEqual({
      ok: false,
      problem: 'TYPE',
    });
    expect(await inspectCoverImage(file('image/gif'), size(300, 300))).toMatchObject({
      problem: 'TYPE',
    });
  });

  it('refuses more than 2 MiB before decoding', async () => {
    let decoded = false;
    const result = await inspectCoverImage(file('image/png', COVER_MAX_BYTES + 1), async () => {
      decoded = true;
      return { width: 300, height: 300 };
    });
    expect(result).toEqual({ ok: false, problem: 'SIZE' });
    expect(decoded).toBe(false);
  });

  it.each([
    [199, 400],
    [400, 150],
    [4097, 800],
    [800, 5000],
  ])('refuses %i x %i pixels', async (w, h) => {
    expect(await inspectCoverImage(file('image/webp'), size(w, h))).toEqual({
      ok: false,
      problem: 'DIMENSIONS',
    });
  });

  it('accepts the limits and returns base64 without a data prefix', async () => {
    const result = await inspectCoverImage(file('image/jpeg', 3), size(200, 4096));
    expect(result).toMatchObject({ ok: true, width: 200, height: 4096, sizeBytes: 3 });
    expect(result.ok && result.imageBase64).toBe('AAAA');
  });

  it('reports a file that cannot be decoded', async () => {
    const result = await inspectCoverImage(file('image/png'), async () => {
      throw new Error('bad');
    });
    expect(result).toEqual({ ok: false, problem: 'UNREADABLE' });
  });
});
