/**
 * The mount-time preloader reads every page of every lane for a FILE asset and no
 * lane at all for a live source, whose lanes grow for as long as it is watched
 */
import { act, render, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { assetMock, barsMock, lanesMock } = vi.hoisted(() => ({
  assetMock: vi.fn(),
  barsMock: vi.fn(),
  lanesMock: vi.fn(),
}));

vi.mock('../../api/queries', () => ({
  useAsset: () => ({ data: assetMock() }),
}));

vi.mock('../../api/entities', () => ({
  useAssetEntities: () => ({ data: [] }),
}));

vi.mock('../../api/segments', async () => {
  const actual = await vi.importActual<typeof import('../../api/segments')>('../../api/segments');
  return {
    ...actual,
    useMarkerBars: () => ({ data: barsMock() }),
    useNamespaceSegments: (...args: unknown[]) => {
      lanesMock(...args);
      return { data: undefined };
    },
  };
});

import { AssetDetailInitialLoad } from '../AssetDetailInitialLoad';
import { useAssetDetailActions } from '../../store/assetDetailStore';

function settle(assetId: string) {
  const { result } = renderHook(() => useAssetDetailActions());
  act(() => result.current.markPlayerSettled(assetId));
}

const bars = [
  { namespace: 'audio.transcript', alias: 'production' },
  { namespace: 'audio.speaker-turns', alias: 'production' },
];

describe('AssetDetailInitialLoad', () => {
  beforeEach(() => settle('a1'));

  it('reads nothing until the player has settled', () => {
    settle('other-asset');
    assetMock.mockReturnValue({ assetId: 'a1', type: 'video' });
    barsMock.mockClear().mockReturnValue(bars);
    lanesMock.mockClear();
    render(<AssetDetailInitialLoad assetId="a1" />);
    expect(barsMock).not.toHaveBeenCalled();
    expect(lanesMock).not.toHaveBeenCalled();

    settle('a1');
    expect(lanesMock).toHaveBeenCalled();
  });

  it('preloads every lane of a file asset', () => {
    assetMock.mockReturnValue({ assetId: 'a1', type: 'video' });
    barsMock.mockReturnValue(bars);
    lanesMock.mockClear();
    render(<AssetDetailInitialLoad assetId="a1" />);
    expect(lanesMock.mock.calls.map((c) => c[1])).toEqual([
      'audio.transcript',
      'audio.speaker-turns',
    ]);
    expect(
      lanesMock.mock.calls.every((c) => (c[3] as { autoFetchAll: boolean }).autoFetchAll)
    ).toBe(true);
  });

  it('preloads no lane of a live source', () => {
    assetMock.mockReturnValue({
      assetId: 'a1',
      type: 'video',
      sourceRef: 'src-1',
      mediaTimeline: { start: '0', head: '60', end: null, liveness: 'live' },
    });
    barsMock.mockReturnValue(bars);
    lanesMock.mockClear();
    render(<AssetDetailInitialLoad assetId="a1" />);
    expect(lanesMock).not.toHaveBeenCalled();
  });

  it('waits for the asset before deciding', () => {
    assetMock.mockReturnValue(undefined);
    barsMock.mockReturnValue(bars);
    lanesMock.mockClear();
    render(<AssetDetailInitialLoad assetId="a1" />);
    expect(lanesMock).not.toHaveBeenCalled();
  });
});
