/**
 * The results panel lays its cards out by its own width, with Console's real card grid: two per
 * row at the panel's 480 px default (as the mock-up and the build before the redo had), one
 * only when the panel itself is too narrow for two, more when it is dragged wider. The
 * window's width plays no part.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/features/spaces/useSpaceT', () => ({ useSpaceT: () => (key: string) => key }));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/shared/components/cards', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/cards')>()),
  useAssetCardActions: () => ({ getActions: () => [], dialogs: null }),
}));

import { ResultCards } from '@/spaces/agents/src/ResultCards';
import type { ResultHit } from '@/spaces/agents/src/resultRows';

const hit = (n: number): ResultHit => ({
  documentKind: 'asset',
  assetId: `a${n}`,
  title: `clip ${n}`,
  assetType: 'image',
  thumbnailPath: `/media/thumb/a${n}.jpg`,
});

/** The grid's width inside a panel of `panel` px: its 1 px border and 12 px padding each side. */
const inside = (panel: number) => panel - 1 - 24;

let gridWidth = 0;
// jsdom has no layout: the grid reads its own width, and the virtualizer the scroller's height.
const originals = (['clientWidth', 'offsetHeight', 'offsetWidth'] as const).map(
  (name) => [name, Object.getOwnPropertyDescriptor(HTMLElement.prototype, name)] as const
);
beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get(this: HTMLElement) {
      return this.getAttribute('role') === 'list' ? gridWidth : 0;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
    configurable: true,
    get: () => 2000,
  });
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
    configurable: true,
    get: () => gridWidth,
  });
});
afterEach(() => {
  for (const [name, descriptor] of originals) {
    if (descriptor) Object.defineProperty(HTMLElement.prototype, name, descriptor);
  }
});

function draw(count: number, panel: number) {
  gridWidth = inside(panel);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <div style={{ height: 2000, overflowY: 'auto' }}>
        <ResultCards
          hits={Array.from({ length: count }, (_, i) => hit(i + 1))}
          canOpen={() => true}
          onOpenAsset={vi.fn()}
        />
      </div>
    </QueryClientProvider>
  );
}

/** Cards per row in the first row, read from the row's grid template. */
function perRow(): number {
  const list = screen.getByRole('list', { name: 'RESULTS.LIST_LABEL' });
  const row =
    list.querySelector<HTMLElement>('[data-index="0"] [style*="grid-template-columns"]') ??
    list.querySelector<HTMLElement>('[style*="grid-template-columns"]');
  const match = /repeat\((\d+)/.exec(row?.style.gridTemplateColumns ?? '');
  return match ? Number(match[1]) : NaN;
}

describe('result cards in the panel', () => {
  it.each([1, 2, 3, 9])('%i card(s) at the 480 px default: two per row', (count) => {
    draw(count, 480);
    expect(perRow()).toBe(2);
    // The cards are drawn (the grid draws the rows in view and a few more, not all nine).
    const drawn = within(screen.getByRole('list')).getAllByRole('listitem').length;
    expect(drawn).toBeGreaterThanOrEqual(Math.min(count, 4));
    expect(drawn).toBeLessThanOrEqual(count);
  });

  it('one per row when the panel is at its 360 px least, also in a wide window', () => {
    window.innerWidth = 1920;
    draw(3, 360);
    expect(perRow()).toBe(1);
  });

  it('one per row in the narrow sheet (a 390 px phone screen)', () => {
    draw(3, 390);
    expect(perRow()).toBe(1);
  });

  it('three per row once the panel is dragged to 720 px', () => {
    draw(6, 720);
    expect(perRow()).toBe(3);
  });
});
