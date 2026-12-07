/**
 * The media player region must NOT let a click navigate an ANCESTOR anchor.
 *
 * THE BUG THIS PINS (live report)
 * The entity detail view wraps each linked-asset tile in a router `<Link>` — a real
 * `<a href>`. The card's video/audio renderer stops React propagation so the press
 * never reaches `CardRoot`, but stopPropagation does NOT prevent a NATIVE default,
 * so a plain click on the play button followed the anchor's href to the asset
 * detail page instead of just toggling playback.
 *
 * The fix is `preventDefault()` on the player wrapper's click: the browser's native
 * anchor navigation is cancelled, and a router `Link` (which skips client-side
 * navigation when `defaultPrevented`) does nothing either. Clicks OUTSIDE the player
 * region never reach this handler, so the rest of the card still navigates — the
 * intended split (control the player; click elsewhere to open the asset).
 *
 * `/assets` is unaffected: its `AssetCard` has no ancestor anchor and there is no
 * default to cancel; the same stopPropagation still gates its `onPress`.
 *
 * The player itself never mounts here — the global test IntersectionObserver never
 * intersects, so `useCardPlayerSlot` keeps the renderer on its poster. The wrapper
 * that carries the guard is present in both states, which is exactly what is asserted.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, cleanup, fireEvent } from '@testing-library/react';
import { VideoRenderer } from '../VideoRenderer';
import { AudioRenderer } from '../AudioRenderer';
import type { AssetCardData } from '../../../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

// The player module loads ~1MB of JS/CSS on demand; the renderers warm it in an
// effect. No player mounts in this test (observer never intersects), so a no-op
// preload is all that is needed and it keeps the bundle out of the test.
vi.mock('@/shared/player', () => ({
  useOmakasePlayer: () => ({
    containerRef: { current: null },
    isReady: false,
    error: null,
    state: { playing: false },
  }),
  preloadOmakasePlayer: vi.fn(),
}));

vi.mock('@/features/asset-detail/api/playback', () => ({
  useAssetPlaybackUrl: () => ({ data: undefined, isError: false }),
}));

const videoAsset: AssetCardData = {
  id: 'a-1',
  filename: 'clip.mp4',
  fileType: 'Video',
  dateCreated: '',
  dateModified: '',
  type: 'video',
  thumbnail: '/media/thumb/a-1.webp',
};

const audioAsset: AssetCardData = {
  ...videoAsset,
  id: 'a-2',
  filename: 'track.mp3',
  fileType: 'Audio',
  type: 'audio',
};

afterEach(cleanup);

/**
 * Render the renderer inside a real anchor, click the player wrapper, and report
 * whether the click's default was prevented — i.e. whether the anchor would have
 * navigated. Mirrors the entity-detail DOM (tile nested in `AssetLink`).
 */
function clickPlayerRegion(node: React.ReactNode): boolean {
  const { container } = render(<a href="/assets/a-1">{node}</a>);
  // The player wrapper is the anchor's own child (the element carrying the guard),
  // not the poster <img> nested inside it — both expose role="img", so target the
  // wrapper structurally.
  const region = container.querySelector('a > div');
  if (!region) throw new Error('player wrapper not found');
  const event = new MouseEvent('click', { bubbles: true, cancelable: true });
  fireEvent(region, event);
  return event.defaultPrevented;
}

describe('a click on the video player region', () => {
  it('prevents the default so an ancestor anchor does not navigate', () => {
    expect(
      clickPlayerRegion(<VideoRenderer data={videoAsset} size="small" thumbnailScale="fit" />)
    ).toBe(true);
  });
});

describe('a click on the audio player region', () => {
  it('prevents the default so an ancestor anchor does not navigate', () => {
    expect(
      clickPlayerRegion(<AudioRenderer data={audioAsset} size="small" thumbnailScale="fit" />)
    ).toBe(true);
  });
});
