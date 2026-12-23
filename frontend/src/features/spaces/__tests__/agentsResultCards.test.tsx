/**
 * Agents draws search results with Console's own asset card (`AssetCard` in a card grid).
 * The grid is a plain list here (jsdom has no layout); the card and its data mapping are real.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/features/spaces/useSpaceT', () => ({ useSpaceT: () => (key: string) => key }));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/shared/components/cards', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/cards')>();
  return {
    ...actual,
    VirtualCardGrid: ({
      items,
      renderCard,
      onOpen,
      'aria-label': label,
    }: {
      items: { id: string }[];
      renderCard: (item: { id: string }, onPress: () => void) => React.ReactNode;
      onOpen?: (item: { id: string }) => void;
      'aria-label': string;
    }) => (
      <div role="list" aria-label={label}>
        {items.map((item) => (
          <div role="listitem" key={item.id}>
            {renderCard(item, () => onOpen?.(item))}
          </div>
        ))}
      </div>
    ),
    useAssetCardActions: () => ({
      getActions: () =>
        [
          ['open', 'primary'],
          ['favorite', 'inline'],
          ['addToBin', 'inline'],
          ['delete', 'overflow'],
        ].map(([id, placement]) => ({
          id,
          labelKey: `CARD_ACTIONS.${id.toUpperCase()}`,
          icon: () => null,
          placement,
          onAction: () => {},
        })),
      dialogs: null,
    }),
  };
});

import { ResultCards } from '@/spaces/agents/src/ResultCards';
import { toAssetRows, type ResultHit } from '@/spaces/agents/src/resultRows';
import { canStoreRequest } from '@/spaces/agents/src/tabRules';

const canOpen = (id: string) =>
  canStoreRequest({ tool: 'get_asset', args: { asset_id: id } }) as boolean;
const hit = (n: number, extra: Partial<ResultHit> = {}): ResultHit => ({
  documentKind: 'asset',
  assetId: `a${n}`,
  title: `clip ${n}`,
  assetType: 'video',
  thumbnailPath: `/media/thumb/a${n}.jpg`,
  ...extra,
});

function draw(hits: ResultHit[], onOpenAsset = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ResultCards hits={hits} canOpen={canOpen} onOpenAsset={onOpenAsset} />
    </QueryClientProvider>
  );
  return onOpenAsset;
}

describe('toAssetRows', () => {
  it('keeps one row per asset, in order', () => {
    const rows = toAssetRows([hit(1), hit(2), hit(1, { title: 'again' })], canOpen);
    expect(rows.map((r) => r.id)).toEqual(['a1', 'a2']);
    expect(rows[0].item.title).toBe('clip 1');
  });

  it('turns a moment into its owning asset', () => {
    const [row] = toAssetRows(
      [
        {
          documentKind: 'segment',
          assetId: 'a9',
          docId: 'd',
          assetTitle: 'from the moment',
          owningAsset: { title: 'owner title', assetType: 'audio', thumbnailPath: '/t.jpg' },
        },
      ],
      canOpen
    );
    expect(row.item).toMatchObject({
      documentKind: 'asset',
      assetId: 'a9',
      title: 'owner title',
      assetType: 'audio',
      thumbnailPath: '/t.jpg',
    });
  });

  it('uses the moment’s own title and type when the asset could not be read', () => {
    const [row] = toAssetRows(
      [{ documentKind: 'segment', assetId: 'a9', assetTitle: 'T', assetType: 'video' }],
      canOpen
    );
    expect(row.item).toMatchObject({ title: 'T', assetType: 'video' });
  });

  it('drops a hit with no id, a bad id, or an id the tab rules refuse', () => {
    const rows = toAssetRows(
      [{ title: 'no id' }, hit(1, { assetId: '../x' }), hit(2, { assetId: 'a b' }), hit(3)],
      canOpen
    );
    expect(rows.map((r) => r.id)).toEqual(['a3']);
  });
});

describe('ResultCards', () => {
  it('0 results: a note, no card', () => {
    draw([]);
    expect(screen.getByText('RESULTS.NONE')).toBeInTheDocument();
    expect(screen.queryByRole('article')).toBeNull();
  });

  it('1 result: one card with its name and type chip', () => {
    draw([hit(1)]);
    const card = screen.getByRole('article', { name: 'clip 1' });
    expect(within(card).getAllByText('Video').length).toBeGreaterThan(0);
  });

  it('3 results: three cards in order', () => {
    draw([hit(1), hit(2), hit(3)]);
    expect(screen.getAllByRole('article').map((c) => c.getAttribute('aria-label'))).toEqual([
      'clip 1',
      'clip 2',
      'clip 3',
    ]);
  });

  it('50 results: fifty cards', () => {
    draw(Array.from({ length: 50 }, (_, i) => hit(i + 1)));
    expect(screen.getAllByRole('article')).toHaveLength(50);
  });

  it('a result with no thumbnail still gets a card', () => {
    draw([hit(1, { thumbnailPath: undefined })]);
    expect(screen.getByRole('article', { name: 'clip 1' })).toBeInTheDocument();
  });

  it('a very long file name is the card name and does not stop the card', () => {
    const long = `${'long-name-'.repeat(30)}.mp4`;
    draw([hit(1, { title: long })]);
    expect(screen.getByRole('article', { name: long })).toBeInTheDocument();
  });

  it('a result with no title shows its id', () => {
    draw([hit(1, { title: undefined })]);
    expect(screen.getByRole('article', { name: 'a1' })).toBeInTheDocument();
  });

  it('pressing a card opens that asset in the Space', async () => {
    const open = draw([hit(1), hit(2)]);
    await userEvent.click(screen.getByRole('article', { name: 'clip 2' }));
    expect(open).toHaveBeenCalledWith('a2');
  });

  it('the Details action opens the asset in the Space, not Console', async () => {
    const open = draw([hit(1), hit(2)]);
    const detailsButtons = screen.getAllByRole('button', { name: /OPEN/ });
    await userEvent.click(detailsButtons[1]);
    expect(open).toHaveBeenCalledWith('a2');
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('has no selection box, and no "add to bin" action', () => {
    draw([hit(1)]);
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByRole('button', { name: /ADDTOBIN/ })).toBeNull();
    expect(screen.getByRole('button', { name: /FAVORITE/ })).toBeInTheDocument();
  });
});
