import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { EntityCardModel } from '@/features/entities/model/entityCard';

const mocks = vi.hoisted(() => ({
  navigate: vi.fn(),
  add: vi.fn(),
  remove: vi.fn(),
  favorites: [] as Array<{ itemId: string; itemType?: string }>,
  onDelete: undefined as undefined | ((entityId: string, name?: string) => void),
  toast: { error: vi.fn() },
}));

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => mocks.navigate }));
vi.mock('@/features/entities/contexts', () => ({
  useOptionalEntityActionsContext: () => (mocks.onDelete ? { onDelete: mocks.onDelete } : null),
}));
vi.mock('@/features/me/hooks/useFavoriteStatus', () => ({
  useFavoriteStatus: (itemType: string, ids: readonly string[]) => {
    const favoriteIds = new Set(
      mocks.favorites
        .filter((f) => (f.itemType ?? 'entity') === itemType && ids.includes(f.itemId))
        .map((f) => f.itemId)
    );
    return {
      favoriteIds,
      isFavorite: (id: string) => favoriteIds.has(id),
      isKnown: () => true,
      isLoading: false,
    };
  },
}));
vi.mock('@/features/me/api/meHooks', () => ({
  useAddFavorite: () => ({ mutateAsync: mocks.add }),
  useRemoveFavorite: () => ({ mutateAsync: mocks.remove }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/shared/toast', () => ({ toast: mocks.toast }));
vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn() } }));

import { useEntityCardActions } from '../useEntityCardActions';

const model = { id: 'entity-1', title: 'Example Person' } as EntityCardModel;
const ENTITY_IDS = [model.id];

beforeEach(() => {
  vi.clearAllMocks();
  mocks.favorites = [];
  mocks.onDelete = undefined;
  mocks.add.mockResolvedValue(undefined);
  mocks.remove.mockResolvedValue(undefined);
});

describe('useEntityCardActions', () => {
  it('resolves Favorite and Details per model on search, never Delete', () => {
    const { result } = renderHook(() => useEntityCardActions('search', ENTITY_IDS));
    const actions = result.current.getActions(model);

    expect(actions.map((action) => [action.id, action.placement])).toEqual([
      ['favorite', 'inline'],
      ['details', 'primary'],
    ]);
    expect(actions[0].labelKey).toBe('entities:CARD_ACTIONS.FAVORITE');
    expect(actions[0].isActive?.(model)).toBe(false);
    expect(actions.find((action) => action.id === 'delete')).toBeUndefined();
  });

  it('changes the favorite label and aria state descriptor for a favorite model', () => {
    mocks.favorites = [{ itemId: model.id }];
    const { result } = renderHook(() => useEntityCardActions('search', ENTITY_IDS));
    const favorite = result.current.getActions(model)[0];

    expect(favorite.labelKey).toBe('entities:CARD_ACTIONS.UNFAVORITE');
    expect(favorite.isActive?.(model)).toBe(true);
  });

  it('navigates Details to the entity detail route', () => {
    const { result } = renderHook(() => useEntityCardActions('search', ENTITY_IDS));
    const details = result.current.getActions(model).find((action) => action.id === 'details')!;

    act(() => void details.onAction(model));

    expect(mocks.navigate).toHaveBeenCalledWith({
      to: '/metadata/entities/$entityId',
      params: { entityId: model.id },
    });
  });

  it('adds danger overflow Delete only to browse with a host callback', () => {
    mocks.onDelete = vi.fn();
    const browse = renderHook(() => useEntityCardActions('browse', ENTITY_IDS));
    const deletion = browse.result.current
      .getActions(model)
      .find((action) => action.id === 'delete')!;

    expect(deletion).toMatchObject({ placement: 'overflow', variant: 'danger' });
    act(() => void deletion.onAction(model));
    expect(mocks.onDelete).toHaveBeenCalledWith(model.id, model.title);

    const search = renderHook(() => useEntityCardActions('search', ENTITY_IDS));
    expect(search.result.current.getActions(model).some((action) => action.id === 'delete')).toBe(
      false
    );
  });

  it('shows a localized failure toast when favorite mutation fails', async () => {
    mocks.add.mockRejectedValue(new Error('nope'));
    const { result } = renderHook(() => useEntityCardActions('search', ENTITY_IDS));

    act(() => void result.current.getActions(model)[0].onAction(model));

    await waitFor(() =>
      expect(mocks.toast.error).toHaveBeenCalledWith('CARD_ACTIONS.FAVORITE_FAILED')
    );
  });
});
