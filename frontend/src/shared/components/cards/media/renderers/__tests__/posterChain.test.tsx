/**
 * The still a video card draws and where its player opens.
 *
 *   plain card       → looked-up frame at the configured second → the card's thumbnail → the player's
 *                      own first frame; the player, once armed, is cued to that frame's second so
 *                      it continues from the picture instead of jumping.
 *   time-coded card  → (a search moment, an entity's key art) its producer already supplied the
 *                      right frame and the time; no second lookup, and the player opens AT its time.
 *
 * Arming is by intent (hover/focus), and the ~1 MB player module is warmed on the first sign of
 * that intent rather than at idle on every card.
 */
import { cleanup, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { VideoRenderer } from '../VideoRenderer';
import type { AssetCardData } from '../../../types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { debug: vi.fn(), warn: vi.fn(), error: vi.fn() } }));

const seek = vi.fn();
const preload = vi.fn();
const container: { current: HTMLElement | null } = { current: null };
vi.mock('@/shared/player', () => ({
  useOmakasePlayer: () => ({
    containerRef: container,
    isReady: true,
    error: null,
    state: { playing: false, duration: Number.NaN },
    controls: { seek, play: vi.fn() },
  }),
  preloadOmakasePlayer: () => preload(),
}));
vi.mock('@/features/asset-detail/api/playback', () => ({
  useAssetPlayback: () => ({
    data: { url: 'https://example.invalid/proxy.mp4', format: 'mp4', representationId: 'rep-1' },
    isError: false,
  }),
}));

const slot = {
  inView: true,
  shouldMountPlayer: false,
};
const useCardPlayerSlot = vi.fn();
vi.mock('../../useCardPlayerSlot', () => ({
  useCardPlayerSlot: (...args: unknown[]) => {
    useCardPlayerSlot(...args);
    return {
      wrapperRef: { current: null },
      shouldMountPlayer: slot.shouldMountPlayer,
      inView: slot.inView,
      slotProps: {
        onPointerEnter: vi.fn(),
        onPointerLeave: vi.fn(),
        onFocus: vi.fn(),
        onPointerDown: vi.fn(),
      },
      setPlaying: vi.fn(),
    };
  },
}));

const useAssetPoster = vi.fn();
vi.mock('@/shared/media/useAssetPoster', () => ({
  useAssetPoster: (opts: unknown) => useAssetPoster(opts),
}));

const video: AssetCardData = {
  id: 'a-1',
  filename: 'programme.mp4',
  fileType: 'Video',
  dateCreated: '',
  dateModified: '',
  type: 'video',
  thumbnail: '/media/thumb/a-1.webp',
};

const FRAME = 'https://cdn/media/derived/f_.0000003.jpg';
const framePoster = (frameAtSeconds = 3) => ({
  url: FRAME,
  source: 'frame' as const,
  frameAtSeconds,
  isResolving: false,
});
const thumbPoster = {
  url: video.thumbnail,
  source: 'thumbnail' as const,
  frameAtSeconds: undefined,
  isResolving: false,
};

const shown = (root: HTMLElement) => root.querySelector('img')?.getAttribute('src');

beforeEach(() => {
  vi.useFakeTimers();
  seek.mockClear();
  preload.mockClear();
  useCardPlayerSlot.mockClear();
  useAssetPoster.mockReset();
  useAssetPoster.mockReturnValue(thumbPoster);
  slot.inView = true;
  slot.shouldMountPlayer = false;
  container.current = null;
});
afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

describe('the still on a plain card', () => {
  it('draws the looked-up frame', () => {
    useAssetPoster.mockReturnValue(framePoster());
    const { container: root } = render(
      <VideoRenderer data={video} size="medium" thumbnailScale="fill" />
    );
    expect(shown(root)).toBe(FRAME);
  });

  it('draws the card’s own thumbnail when there is no frame', () => {
    const { container: root } = render(
      <VideoRenderer data={video} size="medium" thumbnailScale="fill" />
    );
    expect(shown(root)).toBe(video.thumbnail);
  });

  it('draws the placeholder — leaving the player’s first frame to take over — with neither', () => {
    useAssetPoster.mockReturnValue({ url: undefined, source: 'none', frameAtSeconds: undefined });
    const { container: root } = render(
      <VideoRenderer
        data={{ ...video, thumbnail: undefined }}
        size="medium"
        thumbnailScale="fill"
      />
    );
    expect(root.querySelector('img')).toBeNull();
  });

  it('looks the frame up for the asset, with the card’s thumbnail as the fallback', () => {
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(useAssetPoster).toHaveBeenCalledWith(
      expect.objectContaining({ assetId: 'a-1', thumbnail: video.thumbnail, enabled: true })
    );
  });

  it('does not look anything up for a card nowhere near the viewport', () => {
    slot.inView = false;
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(useAssetPoster).toHaveBeenCalledWith(expect.objectContaining({ enabled: false }));
  });
});

describe('a time-coded card is left alone', () => {
  const timeCoded = { ...video, cueSeconds: 90, thumbnail: 'https://cdn/moment-frame.jpg' };

  it('skips the lookup — its producer already chose the frame', () => {
    render(<VideoRenderer data={timeCoded} size="medium" thumbnailScale="fill" />);
    expect(useAssetPoster).toHaveBeenCalledWith(expect.objectContaining({ enabled: false }));
  });

  it('draws the frame its producer supplied, not whatever the lookup returns', () => {
    useAssetPoster.mockReturnValue(framePoster());
    const { container: root } = render(
      <VideoRenderer data={timeCoded} size="medium" thumbnailScale="fill" />
    );
    expect(shown(root)).toBe('https://cdn/moment-frame.jpg');
  });

  it('opens the player at its time', () => {
    slot.shouldMountPlayer = true;
    render(<VideoRenderer data={timeCoded} size="medium" thumbnailScale="fill" />);
    expect(seek).toHaveBeenCalledWith(90);
  });
});

describe('where an armed plain card’s player opens', () => {
  beforeEach(() => {
    slot.shouldMountPlayer = true;
  });

  it('at the second of the frame it was showing, so there is no jump', () => {
    useAssetPoster.mockReturnValue(framePoster(3));
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(seek).toHaveBeenCalledWith(3);
  });

  it('at the frame actually found, not the second asked for — a short video clamps', () => {
    useAssetPoster.mockReturnValue(framePoster(1));
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(seek).toHaveBeenCalledWith(1);
  });

  it('at the start when the thumbnail is all there is — nothing says where it is from', () => {
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(seek).not.toHaveBeenCalled();
  });

  it('at the start when the configured second is 0', () => {
    useAssetPoster.mockReturnValue(framePoster(0));
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(seek).not.toHaveBeenCalled();
  });
});

describe('arming', () => {
  it('is by hover or focus unless the surface says otherwise', () => {
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(useCardPlayerSlot).toHaveBeenCalledWith(expect.any(String), { armOn: 'hover' });
  });

  it('respects a surface that asks for in-view arming', () => {
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" armOn="in-view" />);
    expect(useCardPlayerSlot).toHaveBeenCalledWith(expect.any(String), { armOn: 'in-view' });
  });
});

describe('warming the player module', () => {
  it('does not happen at mount — a page of posters must not pay for players nobody arms', () => {
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    expect(preload).not.toHaveBeenCalled();
  });

  it('happens on the first sign of pointer intent', () => {
    const { container: root } = render(
      <VideoRenderer data={video} size="medium" thumbnailScale="fill" />
    );
    fireEvent.pointerEnter(root.firstElementChild as Element);
    expect(preload).toHaveBeenCalled();
  });

  it('happens on keyboard focus too', () => {
    const { container: root } = render(
      <VideoRenderer data={video} size="medium" thumbnailScale="fill" />
    );
    fireEvent.focus(root.firstElementChild as Element);
    expect(preload).toHaveBeenCalled();
  });
});
