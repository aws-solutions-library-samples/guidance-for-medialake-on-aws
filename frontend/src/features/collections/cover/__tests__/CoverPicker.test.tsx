import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  setCover: vi.fn(),
  resetCover: vi.fn(),
  inspect: vi.fn(),
  credits: { data: undefined as unknown, isError: false },
  hydrated: {} as Record<string, unknown>,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn() } }));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/ui/primitives')>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock('../../api', () => ({
  useSetCover: () => ({ mutateAsync: m.setCover, isPending: false }),
  useResetCover: () => ({ mutateAsync: m.resetCover, isPending: false }),
  useCoverCredits: () => m.credits,
  useHydratedItem: (input: { refKey: string }) => ({ item: m.hydrated[input.refKey] }),
  useHydratedItems: () => ({ map: m.hydrated }),
}));
vi.mock('../../mappers', () => ({ useOwnerNames: () => () => 'Alice' }));
vi.mock('../useCoverImageUrl', () => ({
  useCoverImageUrl: (path: string | null) => ({
    url: path ? 'blob:preview' : null,
    isLoading: false,
    isError: false,
  }),
}));
vi.mock('../useImageAssetCandidates', () => ({
  useImageAssetCandidates: () => ({
    data: [{ assetId: 'a-9', title: 'Sunset', thumbnailPath: null }],
    isLoading: false,
    isError: false,
  }),
}));
vi.mock('../inspectCoverImage', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../inspectCoverImage')>()),
  inspectCoverImage: (...args: unknown[]) => m.inspect(...args),
}));

import { makeCollection, autoCover } from '../../__tests__/fixtures';
import { toCollectionSummary } from '../../mappers/collectionSummary';
import type { CollectionCover } from '../../types';
import { CoverPicker } from '../CoverPicker';

const summary = (cover: Partial<CollectionCover> = {}, level: 'owner' | 'viewer' = 'owner') =>
  toCollectionSummary(
    makeCollection({
      cover: { ...autoCover, ...cover },
      myPermission: { level, sourceId: null, inherited: false, canDelete: level === 'owner' },
    })
  );

beforeEach(() => {
  vi.clearAllMocks();
  m.setCover.mockResolvedValue({});
  m.resetCover.mockResolvedValue({});
  m.credits = { data: undefined, isError: false };
  m.hydrated = {};
});

describe('CoverPicker', () => {
  it('asks to save a new collection first', () => {
    render(<CoverPicker collection={null} />);
    expect(screen.getByText('COVER_PICKER.SAVE_FIRST')).toBeInTheDocument();
  });

  it('shows three slots with their source and who set it', () => {
    render(
      <CoverPicker
        collection={summary({
          poster: {
            source: 'upload',
            hasImage: true,
            imagePath: '/collections/c-1/cover/poster/image',
            width: 400,
            height: 600,
            setBy: 'user:u-1',
          },
          banner: {
            source: 'asset',
            assetId: 'a-1',
            representation: 'proxy',
            setBy: 'service:p-1',
          },
        })}
      />
    );
    for (const slot of ['poster', 'banner', 'square']) {
      expect(screen.getByTestId(`cover-slot-${slot}`)).toBeInTheDocument();
    }
    const poster = screen.getByTestId('cover-slot-poster');
    expect(within(poster).getByRole('img')).toHaveAttribute('src', 'blob:preview');
    expect(within(poster).getByTestId('cover-source')).toHaveTextContent(
      'COVER_PICKER.SOURCES.UPLOAD · COVER_PICKER.SET_BY:Alice'
    );
    expect(
      within(screen.getByTestId('cover-slot-banner')).getByTestId('cover-source')
    ).toHaveTextContent('COVER_PICKER.SET_BY_SERVICE');
  });

  it('shows the hydrated automatic refs and disables reset', () => {
    m.hydrated = {
      'ASSET#a-1': {
        state: 'found',
        summary: { kind: 'asset', id: 'a-1', title: 'One', thumbnailPath: '/t/1.jpg' },
      },
    };
    render(
      <CoverPicker
        collection={summary({ square: { source: 'auto', refs: [{ refKey: 'ASSET#a-1' }] } })}
      />
    );
    const square = screen.getByTestId('cover-slot-square');
    expect(within(square).getByTestId('cover-auto-preview').querySelector('img')).toHaveAttribute(
      'src',
      '/t/1.jpg'
    );
    expect(screen.getByTestId('cover-square-reset')).toBeDisabled();
  });

  it('uploads a checked image with the credit line', async () => {
    const user = userEvent.setup();
    m.inspect.mockResolvedValue({
      ok: true,
      imageBase64: 'QUJD',
      width: 300,
      height: 300,
      sizeBytes: 3,
    });
    render(<CoverPicker collection={summary()} />);
    await user.type(screen.getByTestId('cover-poster-credit'), ' Photo: Bo ');
    const input = screen.getByTestId('cover-poster-file') as HTMLInputElement;
    await user.upload(input, new File(['abc'], 'a.png', { type: 'image/png' }));
    await waitFor(() =>
      expect(m.setCover).toHaveBeenCalledWith({
        collectionId: 'c-1',
        slot: 'poster',
        data: { source: 'upload', imageBase64: 'QUJD', credit: 'Photo: Bo' },
      })
    );
  });

  it('shows why a file is refused and sends nothing', async () => {
    const user = userEvent.setup();
    m.inspect.mockResolvedValue({ ok: false, problem: 'DIMENSIONS' });
    render(<CoverPicker collection={summary()} />);
    await user.upload(
      screen.getByTestId('cover-banner-file'),
      new File(['abc'], 'a.png', { type: 'image/png' })
    );
    expect(await screen.findByText('COVER_PICKER.PROBLEMS.DIMENSIONS')).toBeInTheDocument();
    expect(m.setCover).not.toHaveBeenCalled();
  });

  it('picks an asset with an optional representation, rejecting a bad one', async () => {
    const user = userEvent.setup();
    render(<CoverPicker collection={summary()} />);
    await user.click(screen.getByTestId('cover-square-asset'));
    await user.click(await screen.findByTestId('cover-asset-option'));
    await user.type(screen.getByTestId('cover-representation'), '-bad');
    expect(screen.getByTestId('cover-asset-confirm')).toBeDisabled();
    await user.clear(screen.getByTestId('cover-representation'));
    await user.type(screen.getByTestId('cover-representation'), 'proxy');
    await user.click(screen.getByTestId('cover-asset-confirm'));
    await waitFor(() =>
      expect(m.setCover).toHaveBeenCalledWith({
        collectionId: 'c-1',
        slot: 'square',
        data: { source: 'asset', assetId: 'a-9', representation: 'proxy' },
      })
    );
  });

  it('resets a slot to automatic', async () => {
    const user = userEvent.setup();
    render(<CoverPicker collection={summary({ poster: { source: 'asset', assetId: 'a-1' } })} />);
    await user.click(screen.getByTestId('cover-poster-reset'));
    expect(m.resetCover).toHaveBeenCalledWith({ collectionId: 'c-1', slot: 'poster' });
  });

  it('hides the controls from a viewer', () => {
    render(<CoverPicker collection={summary({}, 'viewer')} />);
    expect(screen.queryByTestId('cover-poster-upload')).not.toBeInTheDocument();
    expect(screen.getByTestId('cover-slot-poster')).toBeInTheDocument();
  });

  it('lists the credits', () => {
    m.credits = {
      data: [
        { slot: 'poster', source: 'upload', credit: 'Photo: Bo' },
        { slot: 'banner', source: 'asset', assetId: 'a-1', representation: 'proxy' },
      ],
      isError: false,
    };
    render(<CoverPicker collection={summary()} />);
    expect(screen.getAllByTestId('cover-credit')).toHaveLength(2);
  });
});
