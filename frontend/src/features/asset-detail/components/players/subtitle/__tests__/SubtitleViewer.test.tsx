import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/shared/player/useMarkerPalette', () => ({
  useMarkerPalette: () => ({ people: { base: '#f0f', hues: ['#f0f', '#0ff', '#ff0'] } }),
}));

// A 1,500-cue lane, the size of a real broadcast episode, delivered in one page.
const CUES = 1500;
const items = Array.from({ length: CUES }, (_, i) => ({
  id: `c${i}`,
  startMs: i * 2500,
  endMs: i * 2500 + 2000,
  payload: { label: `Cue number ${i}\nsecond line`, speaker: ['ANNA', 'BEN', 'CY'][i % 3] },
}));
const laneData = { pages: [{ items }] };
const noop = vi.fn();
vi.mock('../../../../api/segments', () => ({
  useNamespaceSegments: () => ({
    data: laneData,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: noop,
    isLoading: false,
    error: null,
  }),
}));
const metaData = {
  metadata: {
    'subtitle.summary': {
      validationStatus: 'warnings',
      errorCount: 0,
      warningCount: 2,
      cueCount: CUES,
      findings: [
        { severity: 'warning', code: 'reading_speed', cue: 3, atMs: 7500, message: 'x' },
        { severity: 'warning', code: 'reading_speed', cue: 9, atMs: 22500, message: 'y' },
      ],
    },
  },
};
vi.mock('../../../../api/metadata', () => ({
  useAssetMetadataRead: () => ({ data: metaData }),
}));

// jsdom has no layout: give elements a box. The virtualizer reads offsetWidth/Height for
// the scroll rect (the repo's ResizeObserver mock never fires) and getBoundingClientRect
// for row measurement.
Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
  configurable: true,
  get: () => 800,
});
Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get: () => 800 });
Element.prototype.getBoundingClientRect = function () {
  return {
    x: 0,
    y: 0,
    top: 0,
    left: 0,
    bottom: 68,
    right: 800,
    width: 800,
    height: 68,
    toJSON() {},
  } as DOMRect;
};

const SubtitleViewer = (await import('../SubtitleViewer')).default;
const asset = { assetId: 'a-1', name: 'episode.itt', type: 'timed_text', url: undefined } as never;

describe('SubtitleViewer with a broadcast-sized lane', () => {
  it('renders every cue into one virtual list without a render loop', () => {
    // React error #301 ("too many re-renders") surfaces here as a thrown render.
    const { container } = render(<SubtitleViewer asset={asset} />);
    expect(screen.getByText(/CUE_POSITION.*"total":1500/)).toBeInTheDocument();
    // Only rows near the viewport exist in the DOM; there are no paging controls.
    const rows = container.querySelectorAll('ol li');
    expect(rows.length).toBeGreaterThan(0);
    expect(rows.length).toBeLessThan(CUES);
    expect(screen.queryByText(/EARLIER_CUES|LATER_CUES/)).toBeNull();
  });

  it('seeking far into the file keeps the list consistent', () => {
    render(<SubtitleViewer asset={asset} />);
    const slider = screen.getByRole('slider');
    act(() => {
      fireEvent.keyDown(slider, { key: 'End' });
    });
    expect(slider.getAttribute('aria-valuenow')).toBe(String((CUES - 1) * 2500 + 2000));
    act(() => {
      fireEvent.keyDown(slider, { key: 'Home' });
    });
    expect(slider.getAttribute('aria-valuenow')).toBe('0');
  });

  it('a legend chip seeks to that speaker', () => {
    render(<SubtitleViewer asset={asset} />);
    const ben = screen.getAllByRole('button', { name: /BEN/ })[0];
    fireEvent.click(ben);
    // BEN's first cue is index 1 → 2500 ms
    expect(screen.getByRole('slider').getAttribute('aria-valuenow')).toBe('2500');
  });
});
