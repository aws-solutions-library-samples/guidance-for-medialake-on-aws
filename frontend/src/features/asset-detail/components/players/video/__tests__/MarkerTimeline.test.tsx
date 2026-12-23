/**
 * MarkerTimeline — labelled lanes below the player, sharing the tab's 👁 state.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, render, renderHook, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const { requestTransitionMock } = vi.hoisted(() => ({
  requestTransitionMock: vi.fn(),
}));
vi.mock('../../../../context/SegmentEditorGuardContext', () => ({
  useSegmentEditorGuard: () => ({
    isDirty: false,
    setDirty: vi.fn(),
    requestTransition: requestTransitionMock,
  }),
}));

const barsMock = vi.fn();
const pagesMock = vi.fn();
vi.mock('../../../../api/segments', async () => {
  const actual = await vi.importActual<typeof import('../../../../api/segments')>(
    '../../../../api/segments'
  );
  return {
    ...actual,
    useMarkerBars: () => barsMock(),
    useNamespaceSegments: (...args: unknown[]) => pagesMock(...args),
  };
});

// The appearances lane names on-screen faces through `useFaceLabels` (a React Query read).
// This file renders without a QueryClient and is not about face names: no labels.
vi.mock('@/features/entities', async () => {
  const actual = await vi.importActual<typeof import('@/features/entities')>('@/features/entities');
  return { ...actual, useFaceLabels: () => ({ data: undefined }) };
});

import type { MarkerBar } from '../../../../api/segments';
import {
  useAssetDetailActions,
  useCandidateLanes,
  useHiddenLanes,
  useSelectedMarker,
} from '../../../../store/assetDetailStore';
import { detailPlayerTimeStore } from '../../../../store/detailPlayerTimeStore';
import { MarkerTimeline } from '../MarkerTimeline';
import { formatTimecode, rulerTicks, timelineGroups } from '../markerTimelineModel';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { assetDetailKeys } from '../../../../api/keys';
import { AssetWallClockProvider } from '../../../../hooks/useAssetTimeFormat';
import { setPreferredTimeZone } from '@/shared/utils/timeZone';

function bar(over: Partial<MarkerBar> & Pick<MarkerBar, 'namespace' | 'group'>): MarkerBar {
  const alias = over.alias ?? 'production';
  return {
    id: `${over.namespace}#${alias}`,
    alias,
    visibilityKey: over.namespace,
    label: over.namespace,
    order: 1,
    version: 1,
    colorToken: 'scenes',
    colorOverride: null,
    markerCount: 1,
    flattenedCount: 0,
    levels: null,
    editable: false,
    editEndpoint: null,
    editableFields: [],
    defaultVisible: true,
    ...over,
  } as MarkerBar;
}

const BARS = [
  bar({ namespace: 'audio.transcript', group: 'audio', label: 'Transcript' }),
  bar({ namespace: 'editorial.stories', group: 'editorial', label: 'Story' }),
  bar({ namespace: 'editorial.stories', group: 'editorial', label: 'Story', alias: 'candidate' }),
  bar({ namespace: 'editorial.stories.pegasus', group: 'editorial', label: 'Story (Pegasus)' }),
];

function page(namespace: string) {
  return {
    data: {
      pages: [
        {
          namespace,
          items: [
            {
              id: `${namespace}-1`,
              startMs: 10_000,
              endMs: 20_000,
              payload: { label: 'Budget' },
            },
          ],
          pagination: { nextCursor: null, hasMore: false },
        },
      ],
    },
    hasNextPage: false,
    isFetchingNextPage: false,
    isFetchNextPageError: false,
    fetchNextPage: vi.fn(),
  };
}

function resetStore() {
  const { result } = renderHook(() => ({
    actions: useAssetDetailActions(),
    hidden: useHiddenLanes(),
    candidates: useCandidateLanes(),
  }));
  act(() => {
    result.current.actions.setLanesHidden(result.current.hidden, false);
    for (const ns of result.current.candidates) result.current.actions.toggleCandidateLane(ns);
    result.current.actions.clearMarkerSelection();
  });
}

beforeEach(() => {
  localStorage.clear();
  resetStore();
  requestTransitionMock.mockReset();
  requestTransitionMock.mockImplementation(async (transition: () => void) => {
    transition();
    return true;
  });
  detailPlayerTimeStore.getState().setDuration(100);
  detailPlayerTimeStore.getState().setCurrentTime(25);
  barsMock.mockReturnValue({ data: BARS });
  pagesMock.mockImplementation((_a: string, namespace: string) => page(namespace));
});
afterEach(() => {
  cleanup();
  barsMock.mockReset();
  pagesMock.mockReset();
});

describe('timelineGroups', () => {
  it('groups rows in server order; a candidate row only once opted in', () => {
    const groups = timelineGroups(BARS, [], []);
    expect(groups.map((g) => [g.group, g.rows.map((r) => r.bar.id)])).toEqual([
      ['audio', ['audio.transcript#production']],
      ['editorial', ['editorial.stories#production', 'editorial.stories.pegasus#production']],
    ]);
    const opted = timelineGroups(BARS, [], ['editorial.stories']);
    expect(opted[1].rows.map((r) => r.bar.id)).toContain('editorial.stories#candidate');
  });

  it('keeps a hidden lane as a dimmed row', () => {
    const groups = timelineGroups(BARS, ['audio.transcript'], []);
    expect(groups[0].rows).toEqual([expect.objectContaining({ visible: false })]);
  });
});

describe('rulerTicks', () => {
  it('picks a round step that keeps labels apart', () => {
    // 47 min over 640 px: at most 10 labels, so 5-minute steps.
    const ticks = rulerTicks(47 * 60_000, 640);
    expect(ticks[1].ms - ticks[0].ms).toBe(300_000);
    expect(ticks.length).toBeLessThanOrEqual(10);
    expect(rulerTicks(0, 640)).toEqual([]);
  });
});

describe('formatTimecode', () => {
  it('formats minutes and hours', () => {
    expect(formatTimecode(65_000)).toBe('1:05');
    expect(formatTimecode(3_725_000)).toBe('1:02:05');
  });
});

describe('MarkerTimeline', () => {
  it('labels every lane in a column beside its track', () => {
    render(<MarkerTimeline assetId="ast-1" />);
    const lane = screen.getByTestId('timeline-lane-editorial.stories.pegasus#production');
    expect(within(lane).getByText('Story (Pegasus)')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.SHELL.SEGMENTS.TIMELINE_TITLE 3')).toBeInTheDocument();
  });

  it('places a marker by time and seeks + selects on click', async () => {
    const onSeek = vi.fn();
    render(<MarkerTimeline assetId="ast-1" onSeek={onSeek} />);
    const marker = screen.getByTestId('timeline-marker-editorial.stories-1');
    expect(marker.style.left).toBe('10%');
    expect(marker.getAttribute('aria-label')).toContain('0:10–0:20 · Budget');
    await userEvent.click(marker);
    expect(requestTransitionMock).toHaveBeenCalledOnce();
    expect(onSeek).toHaveBeenCalledWith(10);
    const { result } = renderHook(() => useSelectedMarker('ast-1'));
    expect(result.current).toMatchObject({
      barId: 'editorial.stories#production',
      segmentId: 'editorial.stories-1',
    });
  });

  it('keeps a dirty marker selection when guarded deselection is cancelled', async () => {
    const onSeek = vi.fn();
    const { result } = renderHook(() => ({
      actions: useAssetDetailActions(),
      selected: useSelectedMarker('ast-1'),
    }));
    act(() => {
      result.current.actions.setMarkerSelection({
        assetId: 'ast-1',
        barId: 'editorial.stories#production',
        segmentId: 'editorial.stories-1',
        startMs: 10_000,
        origin: 'timeline',
      });
    });
    requestTransitionMock.mockResolvedValue(false);

    render(<MarkerTimeline assetId="ast-1" onSeek={onSeek} />);
    const marker = screen.getByTestId('timeline-marker-editorial.stories-1');
    expect(marker).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(marker);

    expect(requestTransitionMock).toHaveBeenCalledOnce();
    expect(onSeek).not.toHaveBeenCalled();
    expect(result.current.selected).toMatchObject({
      barId: 'editorial.stories#production',
      segmentId: 'editorial.stories-1',
    });
  });

  it('keeps a failed lane empty and offers a retry instead of partial markers', async () => {
    const fetchNextPage = vi.fn();
    pagesMock.mockImplementation((_assetId: string, namespace: string) => {
      const result = page(namespace);
      if (namespace !== 'audio.transcript') return result;
      return {
        ...result,
        hasNextPage: true,
        isFetchNextPageError: true,
        fetchNextPage,
      };
    });

    render(<MarkerTimeline assetId="ast-1" />);

    expect(screen.queryByTestId('timeline-marker-audio.transcript-1')).toBeNull();
    const retry = screen.getByRole('button', {
      name: 'DETAIL.SHELL.SEGMENTS.LOAD_FAILED DETAIL.SHELL.SEGMENTS.RETRY',
    });
    await userEvent.click(retry);
    expect(fetchNextPage).toHaveBeenCalledOnce();
  });

  it('draws the playhead from the current time', () => {
    render(<MarkerTimeline assetId="ast-1" />);
    expect(screen.getByTestId('marker-timeline-playhead').style.left).toContain('* 0.25)');
  });

  it('a lane 👁 hides the lane in the shared store and stops fetching it', async () => {
    render(<MarkerTimeline assetId="ast-1" />);
    const { result } = renderHook(() => useHiddenLanes());
    await userEvent.click(screen.getByTestId('timeline-eye-audio.transcript'));
    expect(result.current).toEqual(['audio.transcript']);
    const lastCall = pagesMock.mock.calls.filter((c) => c[1] === 'audio.transcript').pop();
    expect(lastCall?.[3]).toEqual({ enabled: false });
    expect(screen.queryByTestId('timeline-marker-audio.transcript-1')).not.toBeInTheDocument();
  });

  it('group and global 👁 toggle their lanes', async () => {
    render(<MarkerTimeline assetId="ast-1" />);
    const { result } = renderHook(() => useHiddenLanes());
    await userEvent.click(screen.getByTestId('timeline-eye-group-editorial'));
    expect([...result.current].sort()).toEqual(['editorial.stories', 'editorial.stories.pegasus']);
    await userEvent.click(screen.getByTestId('timeline-eye-all'));
    expect(result.current).toHaveLength(3);
    await userEvent.click(screen.getByTestId('timeline-eye-all'));
    expect(result.current).toEqual([]);
  });

  it('collapses a group and the whole timeline', async () => {
    render(<MarkerTimeline assetId="ast-1" />);
    await userEvent.click(screen.getByTestId('timeline-group-editorial'));
    expect(screen.queryByText('Story (Pegasus)')).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId('marker-timeline-toggle'));
    expect(screen.queryByTestId('marker-timeline-rows')).not.toBeInTheDocument();
  });

  it('has its own ruler, and seeking from it follows the pointer', () => {
    const onSeek = vi.fn();
    render(<MarkerTimeline assetId="ast-1" onSeek={onSeek} />);
    const ruler = screen.getByTestId('timeline-ruler-track');
    ruler.getBoundingClientRect = () => ({ left: 100, width: 400 }) as DOMRect;
    act(() => {
      ruler.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: 200 }));
    });
    // A quarter of the way along a 100 s asset.
    expect(onSeek).toHaveBeenCalledWith(25);
    expect(screen.getByRole('slider', { name: /TIMELINE_RULER/ })).toHaveAttribute(
      'aria-valuetext',
      '0:25'
    );
  });

  it('reads time of day for a live source on a real clock, and still seeks in asset time', () => {
    const client = new QueryClient();
    // Time 0 is 2026-12-14T22:09:07Z, 17:09:07 in New York.
    client.setQueryData(assetDetailKeys.detail('ast-1'), {
      assetId: 'ast-1',
      mediaTimeline: {
        start: (BigInt(Date.UTC(2026, 11, 14, 22, 9, 7)) * 1_000_000n).toString(),
        clock: { kind: 'epoch_utc' },
      },
    });
    setPreferredTimeZone('America/New_York');
    const onSeek = vi.fn();
    try {
      render(
        <QueryClientProvider client={client}>
          <AssetWallClockProvider assetId="ast-1">
            <MarkerTimeline assetId="ast-1" onSeek={onSeek} />
          </AssetWallClockProvider>
        </QueryClientProvider>
      );
      expect(screen.getByRole('slider', { name: /TIMELINE_RULER/ })).toHaveAttribute(
        'aria-valuetext',
        '17:09:32'
      );
      const marker = screen.getByTestId('timeline-marker-editorial.stories-1');
      expect(marker.getAttribute('aria-label')).toContain('17:09:17–17:09:27 · Budget');
      const ruler = screen.getByTestId('timeline-ruler-track');
      ruler.getBoundingClientRect = () => ({ left: 100, width: 400 }) as DOMRect;
      act(() => {
        ruler.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: 200 }));
      });
      expect(onSeek).toHaveBeenCalledWith(25);
    } finally {
      setPreferredTimeZone(null);
    }
  });

  it('switches to compact rows and remembers it', async () => {
    const { unmount } = render(<MarkerTimeline assetId="ast-1" />);
    const lane = () => screen.getByTestId('timeline-lane-editorial.stories#production');
    expect(lane().className).toContain('h-5');
    await userEvent.click(screen.getByTestId('timeline-density'));
    expect(lane().className).toContain('h-3');
    unmount();
    render(<MarkerTimeline assetId="ast-1" />);
    expect(lane().className).toContain('h-3');
  });

  it('remembers a collapsed group', async () => {
    const { unmount } = render(<MarkerTimeline assetId="ast-1" />);
    await userEvent.click(screen.getByTestId('timeline-group-editorial'));
    unmount();
    render(<MarkerTimeline assetId="ast-1" />);
    expect(screen.queryByText('Story (Pegasus)')).not.toBeInTheDocument();
  });

  it('renders nothing for an asset with no lanes', () => {
    barsMock.mockReturnValue({ data: [] });
    const { container } = render(<MarkerTimeline assetId="ast-1" />);
    expect(container).toBeEmptyDOMElement();
  });
});
