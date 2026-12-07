/**
 * The TAMS segment-host preconnect records an origin only (never a presigned path or
 * query), only from a cross-origin XHR that is not the API, and only from this player's
 * own reads; it adds one preconnect link per origin.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  preconnectSegmentOrigin,
  storedSegmentOrigin,
  watchSegmentOrigin,
} from '../segmentPreconnect';

const CONNECTOR = 'a4189fef-4438-4dcf-be28-31e56403fdac';
const KEY = `ml.tams.segmentOrigin.${CONNECTOR}`;
const SEGMENT =
  'https://store-bucket.s3.amazonaws.com/0280d4fa-b610?AWSAccessKeyId=AKIA&Signature=sig&Expires=1';

type Entry = Pick<PerformanceResourceTiming, 'name' | 'initiatorType' | 'startTime'>;

class FakeObserver {
  static last: FakeObserver | null = null;
  disconnected = false;
  constructor(private readonly callback: (list: { getEntries: () => Entry[] }) => void) {
    FakeObserver.last = this;
  }
  observe() {}
  disconnect() {
    this.disconnected = true;
  }
  emit(entries: Entry[]) {
    this.callback({ getEntries: () => entries });
  }
}

beforeEach(() => {
  window.localStorage.clear();
  document.head.querySelectorAll('link[rel="preconnect"]').forEach((link) => link.remove());
  vi.stubGlobal('PerformanceObserver', FakeObserver);
  vi.spyOn(performance, 'now').mockReturnValue(1000);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('watchSegmentOrigin', () => {
  it('records the first segment read as an origin, with no path or query', () => {
    const stop = watchSegmentOrigin(CONNECTOR);
    FakeObserver.last?.emit([
      // Not segment reads: an earlier page's media, a font, the API, same-origin.
      {
        name: 'https://other-bucket.s3.amazonaws.com/x',
        initiatorType: 'xmlhttprequest',
        startTime: 10,
      },
      { name: 'https://fonts.gstatic.com/f.woff2', initiatorType: 'css', startTime: 1100 },
      {
        name: `${window.location.origin}/v1/media/tams/a/flows/f/segments`,
        initiatorType: 'xmlhttprequest',
        startTime: 1200,
      },
      { name: SEGMENT, initiatorType: 'xmlhttprequest', startTime: 1300 },
    ]);

    expect(window.localStorage.getItem(KEY)).toBe('https://store-bucket.s3.amazonaws.com');
    expect(FakeObserver.last?.disconnected).toBe(true);
    stop();
  });

  it('records nothing without a connector', () => {
    watchSegmentOrigin(undefined);
    expect(window.localStorage.length).toBe(0);
  });
});

describe('preconnectSegmentOrigin', () => {
  it('adds one anonymous preconnect link for the stored origin', () => {
    window.localStorage.setItem(KEY, 'https://store-bucket.s3.amazonaws.com');

    preconnectSegmentOrigin(CONNECTOR);
    preconnectSegmentOrigin(CONNECTOR);

    const links = document.head.querySelectorAll<HTMLLinkElement>('link[rel="preconnect"]');
    expect(links).toHaveLength(1);
    expect(links[0].href).toBe('https://store-bucket.s3.amazonaws.com/');
    expect(links[0].crossOrigin).toBe('anonymous');
  });

  it.each([
    'http://store-bucket.s3.amazonaws.com',
    'https://store-bucket.s3.amazonaws.com/key?Signature=x',
    'javascript:alert(1)',
    'not a url',
  ])('ignores a stored value that is not an exact https origin (%s)', (value) => {
    window.localStorage.setItem(KEY, value);
    expect(storedSegmentOrigin(CONNECTOR)).toBeNull();
    preconnectSegmentOrigin(CONNECTOR);
    expect(document.head.querySelectorAll('link[rel="preconnect"]')).toHaveLength(0);
  });
});
