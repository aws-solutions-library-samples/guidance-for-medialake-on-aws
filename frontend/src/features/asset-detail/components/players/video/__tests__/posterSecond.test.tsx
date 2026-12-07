/**
 * Which frame the detail player shows before it plays.
 *
 * The page opened with `?t=42` names a moment — and a bare `?t=` has no `?te=`, so it produces
 * no highlight span. The poster second must come from the start the page was opened at, not from
 * the span, or a deep link shows the generic poster until the seek lands.
 */
import { cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string) => k, currentLanguage: 'en' }),
}));
vi.mock('@byomakase/omakase-player/dist/omakase-player.css', () => ({}));

const useAssetPoster = vi.fn();
vi.mock('@/shared/media/useAssetPoster', () => ({
  useAssetPoster: (opts: unknown) => useAssetPoster(opts),
}));

const useOmakasePlayer = vi.fn();
const setCaptionVisible = vi.fn();
let captionState: 'unavailable' | 'loading' | 'visible' | 'hidden' = 'unavailable';
let playerReady = false;
vi.mock('@/shared/player', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/player')>();
  return {
    ...actual,
    useOmakasePlayer: (opts: unknown) => {
      useOmakasePlayer(opts);
      return {
        containerRef: { current: null },
        state: { playing: false, currentTime: 0, duration: 0, volume: 1, muted: false },
        controls: {},
        timeStore: { getState: () => ({ duration: 0 }) },
        isReady: playerReady,
        isLoading: !playerReady,
        error: null,
        captionState,
        setCaptionVisible,
        markerBarHost: null,
      };
    },
  };
});
vi.mock('../../../../hooks/useMarkerBars', () => ({
  useMarkerBars: () => ({ bars: [], release: vi.fn(), selection: { specs: [] } }),
}));
vi.mock('../../../../hooks/MarkerBarMarkerFeeds', () => ({ MarkerBarMarkerFeeds: () => null }));
vi.mock('../../../../hooks/usePlayerSync', () => ({
  usePlayerSync: () => ({
    getStoredPosition: () => 0,
    getStoredVolume: () => 1,
    syncState: vi.fn(),
    persistPosition: vi.fn(),
  }),
}));
const useSignedLocationUrl = vi.fn((uri: string | undefined) => ({
  data: uri ? 'https://cdn/signed-captions.vtt?sig=1' : undefined,
  isLoading: false,
  isError: false,
}));
vi.mock('../../../../api/playback', () => ({
  managedObjectKey: (uri: string | undefined) =>
    uri?.startsWith('s3://') ? uri.split('/').slice(3).join('/') : '',
  useAssetPlayback: () => ({
    data: { url: 'https://cdn/proxy.mp4', format: 'mp4' },
    isLoading: false,
    isError: false,
  }),
  useScrubThumbnailUrl: () => ({ data: undefined }),
  useSignedLocationUrl: (uri: string | undefined) => useSignedLocationUrl(uri),
}));
const usePlaybackSelection = vi.fn((): unknown => null);
vi.mock('@/features/asset-detail/store', () => ({
  usePlaybackSelection: () => usePlaybackSelection(),
}));
vi.mock('../VideoPlayerControls', () => ({ VideoPlayerControls: () => null }));

import { OmakaseVideoPlayer } from '../OmakaseVideoPlayer';
import { selectCaptionLocation } from '../captionTrack';
import type { Asset } from '../../../../types/asset.types';

const asset = {
  assetId: 'a-1',
  type: 'video',
  url: '/media/proxy/a-1.mp4',
  thumbnailUrl: '/media/thumb/a-1.webp',
} as unknown as Asset;

beforeEach(() => {
  useAssetPoster.mockReset();
  useAssetPoster.mockReturnValue({ url: 'https://cdn/f.jpg', source: 'frame' });
  useOmakasePlayer.mockClear();
  useSignedLocationUrl.mockClear();
  usePlaybackSelection.mockReset();
  usePlaybackSelection.mockReturnValue(null);
  setCaptionVisible.mockReset();
  captionState = 'unavailable';
  playerReady = false;
});
afterEach(cleanup);

describe('the detail player’s poster', () => {
  it('uses the configured filmstrip second without the unreliable poster.jpg fallback', () => {
    render(<OmakaseVideoPlayer asset={asset} />);
    expect(useAssetPoster).toHaveBeenCalledWith({
      assetId: 'a-1',
      seconds: undefined,
    });
  });

  it('asks for the frame at the opened moment for a bare ?t= (no span)', () => {
    render(<OmakaseVideoPlayer asset={asset} startSeconds={42} matchSpan={null} />);
    expect(useAssetPoster).toHaveBeenCalledWith(expect.objectContaining({ seconds: 42 }));
  });

  it('keeps working for a caller that only has a span', () => {
    render(<OmakaseVideoPlayer asset={asset} matchSpan={{ startSeconds: 17.5, endSeconds: 20 }} />);
    expect(useAssetPoster).toHaveBeenCalledWith(expect.objectContaining({ seconds: 17.5 }));
  });

  it('prefers the explicit start over the span’s', () => {
    render(
      <OmakaseVideoPlayer
        asset={asset}
        startSeconds={9}
        matchSpan={{ startSeconds: 17.5, endSeconds: 20 }}
      />
    );
    expect(useAssetPoster).toHaveBeenCalledWith(expect.objectContaining({ seconds: 9 }));
  });

  it('hands whatever the chain chose to the player as its poster', () => {
    render(<OmakaseVideoPlayer asset={asset} startSeconds={5} />);
    expect(useOmakasePlayer).toHaveBeenCalledWith(
      expect.objectContaining({ poster: 'https://cdn/f.jpg' })
    );
  });

  it('passes no poster when the chain found nothing', () => {
    useAssetPoster.mockReturnValue({ url: undefined, source: 'none' });
    render(<OmakaseVideoPlayer asset={asset} />);
    expect(useOmakasePlayer).toHaveBeenCalledWith(expect.objectContaining({ poster: undefined }));
  });
});

const assetWithCaptions = {
  ...asset,
  representations: [
    {
      representationId: 'rep-filmstrip',
      purposes: ['still/filmstrip'],
      technical: { language: 'de' },
      components: [
        {
          componentId: 'component-filmstrip',
          format: 'vtt',
          locations: [
            {
              locationId: 'location-filmstrip',
              uri: 's3://derived/filmstrip.vtt',
              origin: 'managed',
              storageStatus: 'available',
            },
          ],
        },
      ],
    },
    {
      representationId: 'rep-b',
      purposes: ['text/caption'],
      technical: { language: 'fr' },
      components: [
        {
          componentId: 'component-b',
          format: 'vtt',
          locations: [
            {
              locationId: 'location-b',
              uri: 's3://derived/french.vtt',
              origin: 'managed',
              storageStatus: 'available',
            },
          ],
        },
      ],
    },
    {
      representationId: 'rep-a',
      purposes: ['text/caption'],
      technical: { language: 'en-US' },
      components: [
        {
          componentId: 'component-z',
          format: 'vtt',
          locations: [
            {
              locationId: 'location-z',
              uri: 's3://derived/later.vtt',
              origin: 'managed',
              storageStatus: 'available',
            },
          ],
        },
        {
          componentId: 'component-a',
          format: 'VTT',
          locations: [
            {
              locationId: 'location-archived',
              uri: 's3://derived/archived.vtt',
              origin: 'managed',
              storageStatus: 'archived',
            },
            {
              locationId: 'location-connector',
              uri: 's3://external/connector.vtt',
              origin: 'connector',
              storageStatus: 'available',
            },
            {
              locationId: 'location-a',
              uri: 's3://derived/english.vtt',
              origin: 'managed',
              storageStatus: 'available',
            },
          ],
        },
      ],
    },
  ],
} as Asset;

describe('registered WebVTT captions', () => {
  it('selects a text/caption VTT and managed available location deterministically', () => {
    expect(selectCaptionLocation(assetWithCaptions.representations)).toEqual({
      uri: 's3://derived/english.vtt',
      language: 'en-US',
    });
  });

  it('signs the selected URI and passes only the narrow caption descriptor', () => {
    render(<OmakaseVideoPlayer asset={assetWithCaptions} />);

    expect(useSignedLocationUrl).toHaveBeenCalledWith('s3://derived/english.vtt');
    expect(useOmakasePlayer).toHaveBeenCalledWith(
      expect.objectContaining({
        caption: {
          url: 'https://cdn/signed-captions.vtt?sig=1',
          language: 'en-US',
          label: 'PLAYER.CAPTIONS.TRACK_LABEL',
          default: true,
        },
      })
    );
  });

  it('does not attach canonical captions during explicit Files playback', () => {
    usePlaybackSelection.mockReturnValue({ assetId: 'a-1' });
    render(<OmakaseVideoPlayer asset={assetWithCaptions} />);

    expect(useSignedLocationUrl).toHaveBeenCalledWith(undefined);
    expect(useOmakasePlayer).toHaveBeenCalledWith(expect.objectContaining({ caption: undefined }));
  });

  it('leaves caption controls to the native Omakase chroming', () => {
    captionState = 'visible';
    playerReady = true;
    render(<OmakaseVideoPlayer asset={assetWithCaptions} />);

    expect(document.querySelector('[data-testid="video-caption-toggle"]')).toBeNull();
    expect(setCaptionVisible).not.toHaveBeenCalled();
  });
});
