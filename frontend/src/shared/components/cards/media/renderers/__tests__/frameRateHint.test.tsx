/**
 * `AssetCardData.frameRate` reaches the inline player.
 *
 * WHY THIS IS WORTH A TEST OF ITS OWN
 *
 * A card renders no timecode, so a frame rate looks like something a preview could not
 * possibly need — and that reading is what left this surface fragile. Omakase's
 * progressive load REQUIRES a rate: when the caller supplies none, the library asks its
 * bundled prober for `firstVideoTrackFrameRate`, and an empty answer fails the load with
 * "Could not infer frame rate and none was provided". The card then falls back to its
 * poster with nothing to say why. Inference costs `computePacketStats()` — a scan of the
 * track's packets over signed CloudFront, not a header read — so leaving it to the prober
 * makes whether a preview renders contingent on a large ranged read succeeding.
 *
 * The asset-detail player never showed the symptom because it has always passed a rate.
 * These pin the card doing the same, and pin the equally important negative: a card whose
 * data has NO rate must pass none rather than a default, because a wrong rate is worse
 * than an absent one and `undefined` correctly hands the question back to the prober.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, cleanup } from '@testing-library/react';
import { VideoRenderer } from '../VideoRenderer';
import type { AssetCardData } from '../../../types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { debug: vi.fn(), warn: vi.fn(), error: vi.fn() } }));

/** Options the renderer handed the player on the most recent render. */
let captured: Record<string, unknown> | undefined;

vi.mock('@/shared/player', () => ({
  useOmakasePlayer: (options: Record<string, unknown>) => {
    captured = options;
    return {
      containerRef: { current: null },
      isReady: true,
      error: null,
      state: { playing: false, duration: Number.NaN },
      controls: { seek: vi.fn(), play: vi.fn() },
    };
  },
  preloadOmakasePlayer: vi.fn(),
}));

vi.mock('../../useCardPlayerSlot', () => ({
  useCardPlayerSlot: () => ({
    wrapperRef: { current: null },
    shouldMountPlayer: true,
    slotProps: { onPointerEnter: vi.fn(), onFocus: vi.fn(), onPointerDown: vi.fn() },
    setPlaying: vi.fn(),
  }),
}));

vi.mock('@/features/asset-detail/api/playback', () => ({
  useAssetPlayback: () => ({
    data: { url: 'https://example.invalid/proxy.mp4', format: 'mp4', representationId: 'rep-1' },
    isError: false,
  }),
}));

const base: AssetCardData = {
  id: 'a-1',
  filename: 'programme.mp4',
  fileType: 'Video',
  dateCreated: '',
  dateModified: '',
  type: 'video',
  thumbnail: '/media/thumb/a-1.webp',
};

afterEach(() => {
  cleanup();
  captured = undefined;
});

describe('VideoRenderer frame-rate hint', () => {
  it('forwards the card data rate to the player', () => {
    // 30000/1001 — the rational's decimal, which is what the transform projects and
    // what the library accepts. Not the 29.97 label.
    const frameRate = 30000 / 1001;
    render(<VideoRenderer data={{ ...base, frameRate }} size="medium" thumbnailScale="fit" />);
    expect(captured?.frameRate).toBe(frameRate);
  });

  it('passes no rate when the card data has none, rather than defaulting', () => {
    render(<VideoRenderer data={base} size="medium" thumbnailScale="fit" />);
    // Explicitly `undefined`: that is what keeps the library's own inference in play for
    // surfaces whose data carries no rate (a search hit, an entity's art batch). A
    // fabricated default here would put wrong frame numbers on anything that later read
    // this value, which is the failure `resolveAssetFrameRate` exists to prevent.
    expect(captured).toBeDefined();
    expect(captured?.frameRate).toBeUndefined();
  });
});
