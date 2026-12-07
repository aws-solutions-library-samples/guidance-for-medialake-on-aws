import { describe, expect, it, vi } from 'vitest';
import { toast } from '@/shared/components/ui/primitives';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { renderWithProviders as render } from '@/test/utils';
import { EditorRuntime, StaticUrlProvider, getTrackClips } from '../lib';
import { serializeTimelineAssetDrag, TIMELINE_ASSET_DRAG_MIME } from '@/shared/dnd';
import { EditorRuntimeProvider } from '../hooks/EditorRuntimeContext';
import { EditorTimeline } from '../components/EditorTimeline';

/** Minimal DataTransfer stub carrying a timeline-asset payload. */
function dataTransferWith(item: {
  assetId: string;
  name?: string;
  kind: string;
  ref?: Record<string, unknown>;
}) {
  const payload = {
    items: [
      {
        ref: item.ref ?? { kind: 'asset', assetId: item.assetId },
        name: item.name,
        kind: item.kind,
      },
    ],
  };
  const store: Record<string, string> = {
    [TIMELINE_ASSET_DRAG_MIME]: serializeTimelineAssetDrag(payload as never),
    'text/plain': item.name ?? '',
  };
  return {
    types: Object.keys(store),
    getData: (type: string) => store[type] ?? '',
    setData: () => {},
    dropEffect: 'none',
    effectAllowed: 'all',
  } as unknown as DataTransfer;
}

function seededRuntime() {
  const runtime = new EditorRuntime({
    urlProvider: new StaticUrlProvider({ a1: 'u1', a2: 'u2' }),
  });
  runtime.store.dispatch({ type: 'add-track', track: { id: 'v1', kind: 'video', clipIds: [] } });
  // Initial clip's asset kept 'pending' so the timeline does not kick off
  // thumbnail capture (which would touch a real <video> in jsdom).
  runtime.store.dispatch({
    type: 'register-asset',
    asset: { id: 'a1', kind: 'video', source: 'remote', urlRef: 'a1', probeStatus: 'pending' },
  });
  runtime.store.dispatch({
    type: 'insert-clip',
    clip: {
      id: 'c1',
      source: { kind: 'asset', assetId: 'a1' },
      trackId: 'v1',
      startMs: 0,
      endMs: 3000,
      sourceInMs: 0,
      sourceOutMs: 3000,
      playbackRate: 1,
    },
  });
  // The dropped asset is pre-probed ready so appendAssetToTimeline skips probing.
  runtime.store.dispatch({
    type: 'register-asset',
    asset: { id: 'a2', kind: 'video', source: 'remote', urlRef: 'a2', probeStatus: 'pending' },
  });
  runtime.store.dispatch({
    type: 'set-asset-probe',
    assetId: 'a2',
    probeStatus: 'ready',
    previewClass: 'requires-direct',
    durationMs: 2000,
  });
  return runtime;
}

describe('EditorTimeline drag-and-drop (real component)', () => {
  it('appends a dropped bin video as a concatenated clip', async () => {
    const runtime = seededRuntime();
    render(
      <EditorRuntimeProvider runtime={runtime}>
        <EditorTimeline />
      </EditorRuntimeProvider>
    );

    const region = screen.getByRole('region');
    const dt = dataTransferWith({ assetId: 'a2', name: 'second', kind: 'video' });
    fireEvent.dragOver(region, { dataTransfer: dt });
    fireEvent.drop(region, { dataTransfer: dt });

    await waitFor(() => expect(getTrackClips(runtime.store.getDocument(), 'v1')).toHaveLength(2));
    const clips = getTrackClips(runtime.store.getDocument(), 'v1');
    expect(clips[1]!.source).toEqual({ kind: 'asset', assetId: 'a2' });
    expect(clips[1]!.startMs).toBe(3000);
    expect(clips[1]!.endMs).toBe(5000);
    runtime.dispose();
  });

  it("names the dropped moment's range in its confirmation", async () => {
    const success = vi.spyOn(toast, 'success');
    const runtime = seededRuntime();
    render(
      <EditorRuntimeProvider runtime={runtime}>
        <EditorTimeline />
      </EditorRuntimeProvider>
    );
    const region = screen.getByRole('region');
    const dt = dataTransferWith({
      assetId: 'a2',
      name: 'second',
      kind: 'video',
      ref: {
        kind: 'asset_segment',
        assetId: 'a2',
        extent: {
          kind: 'time_range',
          timeRange: {
            start_time: { value: 500, rate: 1000 },
            duration: { value: 1000, rate: 1000 },
          },
        },
      },
    });
    fireEvent.dragOver(region, { dataTransfer: dt });
    fireEvent.drop(region, { dataTransfer: dt });
    await waitFor(() => expect(getTrackClips(runtime.store.getDocument(), 'v1')).toHaveLength(2));
    await waitFor(() =>
      expect(success).toHaveBeenCalledWith(
        'Added 00:00:00.500 → 00:00:01.500 of "second" to the timeline'
      )
    );
    success.mockRestore();
    runtime.dispose();
  });

  it('ignores a drop that does not carry our MIME type', () => {
    const runtime = seededRuntime();
    render(
      <EditorRuntimeProvider runtime={runtime}>
        <EditorTimeline />
      </EditorRuntimeProvider>
    );
    const region = screen.getByRole('region');
    const foreign = {
      types: ['text/plain'],
      getData: () => 'hello',
      setData: () => {},
      dropEffect: 'none',
      effectAllowed: 'all',
    } as unknown as DataTransfer;
    fireEvent.drop(region, { dataTransfer: foreign });
    // Only the seeded clip remains; nothing appended.
    expect(getTrackClips(runtime.store.getDocument(), 'v1')).toHaveLength(1);
    runtime.dispose();
  });
});

describe('EditorTimeline keyboard zoom', () => {
  it('reaches the same minimum and maximum as the toolbar buttons', () => {
    const runtime = seededRuntime();
    const { unmount } = render(
      <EditorRuntimeProvider runtime={runtime}>
        <EditorTimeline />
      </EditorRuntimeProvider>
    );
    const region = screen.getByRole('region', { name: /timeline/i });
    for (let i = 0; i < 20; i += 1) fireEvent.keyDown(region, { key: '+' });
    expect(screen.getByText(/2000 px\/s/i)).toBeInTheDocument();
    for (let i = 0; i < 40; i += 1) fireEvent.keyDown(region, { key: '-' });
    expect(screen.getByText(/1 px\/s/i)).toBeInTheDocument();
    unmount();
    runtime.dispose();
  });
});
