import { waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DiagnosticsBus, PreviewError } from '../lib/diagnostics';
import { createEmptyDocument, type EditorDocument } from '../lib/model';
import * as fmp4 from '../lib/preview/mse/fmp4';
import * as planner from '../lib/preview/mse/planner';
import { SourceBufferCoordinator } from '../lib/preview/mse/coordinator';
import { MsePreviewEngine } from '../lib/preview/mse/engine';

class MockSourceBuffer extends EventTarget {
  updating = false;
  timestampOffset = 0;
  appendWindowStart = 0;
  appendWindowEnd = Number.POSITIVE_INFINITY;
  buffered = { length: 0, start: vi.fn(), end: vi.fn() };
  appendBuffer = vi.fn(() => {
    this.updating = true;
  });
  remove = vi.fn(() => {
    this.updating = true;
  });
  abort = vi.fn(() => {
    this.updating = false;
  });
}

class MockMediaSource extends EventTarget {
  static instances: MockMediaSource[] = [];
  static isTypeSupported = vi.fn(() => true);
  readyState: 'closed' | 'open' | 'ended' = 'closed';
  duration = 0;
  readonly sourceBuffer = new MockSourceBuffer();
  removeSourceBuffer = vi.fn();
  endOfStream = vi.fn();

  constructor() {
    super();
    MockMediaSource.instances.push(this);
  }

  addSourceBuffer = vi.fn(() => {
    this.readyState = 'open';
    return this.sourceBuffer;
  });
}

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((complete, fail) => {
    resolve = complete;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function createEngine(
  urlProvider: { get: () => Promise<string>; refresh?: () => Promise<string> } = {
    get: async () => 'https://example.test/asset.mp4',
  }
) {
  const host = document.createElement('div');
  const onTimeUpdate = vi.fn();
  const onFatalError = vi.fn();
  const engine = new MsePreviewEngine({
    host,
    urlProvider: {
      get: urlProvider.get,
      refresh: urlProvider.refresh ?? urlProvider.get,
    },
    diagnostics: new DiagnosticsBus(),
    onTimeUpdate,
    onEnded: vi.fn(),
    onFatalError,
  });
  return { engine, host, onTimeUpdate, onFatalError };
}

function documentWithClip(): EditorDocument {
  return {
    ...createEmptyDocument(),
    assets: {
      asset: {
        id: 'asset',
        kind: 'video',
        source: 'remote',
        urlRef: 'asset-url',
        probeStatus: 'ready',
        previewClass: 'compatible-sequence',
      },
    },
    tracks: { track: { id: 'track', kind: 'video', clipIds: ['clip'] } },
    clips: {
      clip: {
        id: 'clip',
        source: { kind: 'asset', assetId: 'asset' },
        trackId: 'track',
        startMs: 0,
        endMs: 1_000,
        sourceInMs: 0,
        sourceOutMs: 1_000,
        playbackRate: 1,
      },
    },
    trackOrder: ['track'],
    durationMs: 1_000,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  MockMediaSource.instances = [];
});

describe('MSE resource lifecycle', () => {
  it('settles active coordinator work and releases its object URL exactly once on dispose', async () => {
    vi.stubGlobal('MediaSource', MockMediaSource);
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: vi.fn(() => 'blob:mse-1'),
      revokeObjectURL,
    });
    const video = document.createElement('video');
    const creating = SourceBufferCoordinator.create(video, 'video/mp4', vi.fn());
    const mediaSource = MockMediaSource.instances[0]!;
    mediaSource.dispatchEvent(new Event('sourceopen'));
    const coordinator = await creating;

    const append = coordinator.appendInit(new ArrayBuffer(1), 0);
    expect(mediaSource.sourceBuffer.updating).toBe(true);
    coordinator.dispose();
    coordinator.dispose();

    await expect(append).rejects.toThrow('disposed');
    expect(mediaSource.sourceBuffer.abort).toHaveBeenCalledOnce();
    expect(mediaSource.removeSourceBuffer).toHaveBeenCalledOnce();
    expect(revokeObjectURL).toHaveBeenCalledOnce();
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mse-1');
  });

  it.each(['updateend', 'error'] as const)(
    'waits for abort terminal delivery and ignores a stale %s callback before replacement',
    async (staleEvent) => {
      vi.stubGlobal('MediaSource', MockMediaSource);
      vi.stubGlobal('URL', {
        ...URL,
        createObjectURL: vi.fn(() => 'blob:mse-1'),
        revokeObjectURL: vi.fn(),
      });
      const onError = vi.fn();
      const video = document.createElement('video');
      const creating = SourceBufferCoordinator.create(video, 'video/mp4', onError);
      const mediaSource = MockMediaSource.instances[0]!;
      mediaSource.dispatchEvent(new Event('sourceopen'));
      const coordinator = await creating;
      const addListener = vi.spyOn(mediaSource.sourceBuffer, 'addEventListener');

      const first = coordinator.appendInit(new ArrayBuffer(1), 0);
      const staleCallback = addListener.mock.calls.find(
        ([eventName]) => eventName === staleEvent
      )?.[1] as (event: Event) => void;
      const aborting = coordinator.abort();
      await expect(first).rejects.toMatchObject({ name: 'AbortError' });

      let secondSettled = false;
      const second = coordinator.appendInit(new ArrayBuffer(1), 0).then(() => {
        secondSettled = true;
      });
      staleCallback(new Event(staleEvent));
      await Promise.resolve();
      expect(mediaSource.sourceBuffer.appendBuffer).toHaveBeenCalledOnce();
      expect(secondSettled).toBe(false);
      expect(onError).not.toHaveBeenCalled();

      mediaSource.sourceBuffer.dispatchEvent(new Event('updateend'));
      await aborting;
      expect(mediaSource.sourceBuffer.appendBuffer).toHaveBeenCalledTimes(2);
      expect(secondSettled).toBe(false);

      mediaSource.sourceBuffer.dispatchEvent(new Event('updateend'));
      await second;
      expect(secondSettled).toBe(true);
      coordinator.dispose();
    }
  );

  it('rejects active, queued, and future work when the MediaSource closes', async () => {
    vi.stubGlobal('MediaSource', MockMediaSource);
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: vi.fn(() => 'blob:mse-1'),
      revokeObjectURL: vi.fn(),
    });
    const onError = vi.fn();
    const video = document.createElement('video');
    const creating = SourceBufferCoordinator.create(video, 'video/mp4', onError);
    const mediaSource = MockMediaSource.instances[0]!;
    mediaSource.dispatchEvent(new Event('sourceopen'));
    const coordinator = await creating;

    const active = coordinator.appendInit(new ArrayBuffer(1), 0);
    const queued = coordinator.setDuration(1);
    mediaSource.dispatchEvent(new Event('sourceclose'));

    await expect(active).rejects.toThrow('MediaSource closed');
    await expect(queued).rejects.toThrow('MediaSource closed');
    await expect(coordinator.remove(0, 1)).rejects.toThrow('unavailable');
    expect(onError).toHaveBeenCalledOnce();
    coordinator.dispose();
  });

  it('keeps a coordinator build-local and retains its fatal callback after rebuild', async () => {
    vi.stubGlobal('MediaSource', MockMediaSource);
    const firstAppend = deferred();
    const callbacks: Array<(error: PreviewError) => void> = [];
    const coordinator = (appendInit: () => Promise<void>) => ({
      appendInit: vi.fn(appendInit),
      appendWithWindow: vi.fn(async () => undefined),
      setDuration: vi.fn(async () => undefined),
      abort: vi.fn(async () => undefined),
      remove: vi.fn(async () => undefined),
      getBufferedRanges: vi.fn(() => []),
      dispose: vi.fn(),
    });
    const firstCoordinator = coordinator(() => firstAppend.promise);
    const secondCoordinator = coordinator(async () => undefined);
    vi.spyOn(SourceBufferCoordinator, 'create')
      .mockImplementationOnce(async (_video, _mime, onError) => {
        callbacks.push(onError);
        return firstCoordinator as unknown as SourceBufferCoordinator;
      })
      .mockImplementationOnce(async (_video, _mime, onError) => {
        callbacks.push(onError);
        return secondCoordinator as unknown as SourceBufferCoordinator;
      });
    vi.spyOn(planner, 'buildPlaybackSegments').mockResolvedValue([
      {
        clipId: 'clip',
        assetId: 'asset',
        assetUrl: 'https://example.test/asset.mp4',
        timelineStartMs: 0,
        timelineEndMs: 1_000,
        sourceInMs: 0,
        sourceOutMs: 1_000,
      },
    ]);
    vi.spyOn(fmp4, 'sniffMimeCodecs').mockReturnValue(['video/mp4']);
    const { engine, onFatalError } = createEngine();
    Object.assign(engine as unknown as Record<string, unknown>, {
      getAssetBytes: vi.fn(async () => ({
        init: new Uint8Array([1]),
        media: new Uint8Array([2]),
      })),
    });

    const firstLoad = engine.load(documentWithClip());
    const firstResult = firstLoad.catch((error: unknown) => error);
    await waitFor(() => expect(firstCoordinator.appendInit).toHaveBeenCalledOnce());
    const secondLoad = engine.load(documentWithClip());
    await secondLoad;

    await expect(firstResult).resolves.toMatchObject({ name: 'AbortError' });
    expect(firstCoordinator.dispose).toHaveBeenCalledOnce();
    expect(secondCoordinator.dispose).not.toHaveBeenCalled();
    firstAppend.resolve();
    await Promise.resolve();
    expect(firstCoordinator.dispose).toHaveBeenCalledOnce();

    await engine.rebuild();
    callbacks[1]!(new PreviewError('SOURCE_BUFFER_ERROR', 'post-rebuild failure'));
    expect(onFatalError).toHaveBeenCalledOnce();
    callbacks[0]!(new PreviewError('SOURCE_BUFFER_ERROR', 'stale failure'));
    expect(onFatalError).toHaveBeenCalledOnce();
    engine.dispose();
  });

  it('aborts an in-flight asset fetch when the engine is disposed', async () => {
    vi.stubGlobal('MediaSource', MockMediaSource);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    let fetchSignal: AbortSignal | undefined;
    const fetchStarted = new Promise<void>((resolve) => {
      vi.stubGlobal(
        'fetch',
        vi.fn((_url: string, options?: { signal?: AbortSignal | null }) => {
          fetchSignal = options?.signal ?? undefined;
          resolve();
          return new Promise((_complete, reject) => {
            fetchSignal?.addEventListener('abort', () =>
              reject(new DOMException('Aborted', 'AbortError'))
            );
          });
        })
      );
    });
    const { engine, host, onFatalError } = createEngine();

    const load = engine.load(documentWithClip());
    await fetchStarted;
    engine.dispose();

    expect(fetchSignal?.aborted).toBe(true);
    await expect(load).rejects.toMatchObject({ name: 'AbortError' });
    expect(onFatalError).not.toHaveBeenCalled();
    expect(host).toBeEmptyDOMElement();
  });

  it('waits for a rebuild to finish before playing without aborting its coordinator', async () => {
    const pending = deferred();
    const playSpy = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.stubGlobal(
      'requestAnimationFrame',
      vi.fn(() => 1)
    );
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine } = createEngine();
    const controller = new AbortController();
    const abort = vi.fn(async () => undefined);
    Object.assign(engine as unknown as Record<string, unknown>, {
      operationController: controller,
      operationPromise: pending.promise,
      coordinator: { abort, dispose: vi.fn() },
    });

    let settled = false;
    const play = engine.play().finally(() => {
      settled = true;
    });
    await Promise.resolve();
    expect(settled).toBe(false);
    expect(abort).not.toHaveBeenCalled();
    expect(controller.signal.aborted).toBe(false);
    expect(playSpy).not.toHaveBeenCalled();

    pending.resolve();
    await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());
    await play;
    engine.dispose();
  });

  it('waits for a rebuild to finish before seeking without aborting its coordinator', async () => {
    const pending = deferred();
    const pauseSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'pause')
      .mockImplementation(() => undefined);
    const { engine, onTimeUpdate } = createEngine();
    const controller = new AbortController();
    const abort = vi.fn(async () => undefined);
    Object.assign(engine as unknown as Record<string, unknown>, {
      operationController: controller,
      operationPromise: pending.promise,
      coordinator: { abort, dispose: vi.fn() },
    });

    let settled = false;
    const seek = engine.seek(400).finally(() => {
      settled = true;
    });
    await Promise.resolve();
    expect(settled).toBe(false);
    expect(abort).not.toHaveBeenCalled();
    expect(controller.signal.aborted).toBe(false);
    expect(onTimeUpdate).not.toHaveBeenCalled();

    pending.resolve();
    await seek;
    expect(onTimeUpdate).toHaveBeenCalledWith(0);
    expect(pauseSpy).toHaveBeenCalledOnce();
    engine.dispose();
  });

  it('clears current playback intent when play fails', async () => {
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockRejectedValue(new Error('decoder failed'));
    const pauseSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'pause')
      .mockImplementation(() => undefined);
    const raf = vi.fn(() => 1);
    vi.stubGlobal('requestAnimationFrame', raf);
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine } = createEngine();

    await expect(engine.play()).rejects.toThrow('decoder failed');

    expect(playSpy).toHaveBeenCalledOnce();
    expect(pauseSpy).toHaveBeenCalledOnce();
    expect(raf).not.toHaveBeenCalled();
    engine.dispose();
  });

  it('keeps a newer play active when an older play resolves late', async () => {
    const first = deferred();
    const second = deferred();
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise);
    const pauseSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'pause')
      .mockImplementation(() => undefined);
    vi.stubGlobal(
      'requestAnimationFrame',
      vi.fn(() => 1)
    );
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine } = createEngine();

    const olderPlay = engine.play();
    const olderResult = olderPlay.catch((error: unknown) => error);
    await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());
    const newerPlay = engine.play();
    await expect(olderResult).resolves.toMatchObject({ name: 'AbortError' });
    await waitFor(() => expect(playSpy).toHaveBeenCalledTimes(2));
    second.resolve();
    await newerPlay;
    first.resolve();
    await Promise.resolve();

    expect(playSpy).toHaveBeenCalledTimes(2);
    expect(pauseSpy).not.toHaveBeenCalled();
    engine.dispose();
  });

  it.each(['pause', 'seek'] as const)(
    'does not let a late play defeat a later %s',
    async (intent) => {
      const playing = deferred();
      const playSpy = vi
        .spyOn(HTMLMediaElement.prototype, 'play')
        .mockImplementation(() => playing.promise);
      const pauseSpy = vi
        .spyOn(HTMLMediaElement.prototype, 'pause')
        .mockImplementation(() => undefined);
      const raf = vi.fn(() => 1);
      vi.stubGlobal('requestAnimationFrame', raf);
      vi.stubGlobal('cancelAnimationFrame', vi.fn());
      const { engine, onTimeUpdate } = createEngine();

      const play = engine.play();
      const playResult = play.catch((error: unknown) => error);
      await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());
      if (intent === 'pause') engine.pause();
      else await engine.seek(400);
      await expect(playResult).resolves.toMatchObject({ name: 'AbortError' });

      playing.resolve();
      await Promise.resolve();

      expect(pauseSpy).toHaveBeenCalledTimes(2);
      expect(raf).not.toHaveBeenCalled();
      if (intent === 'seek') expect(onTimeUpdate).toHaveBeenLastCalledWith(0);
      engine.dispose();
    }
  );

  it('preserves desired playback across an overlapping rebuild', async () => {
    const firstPlay = deferred();
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockImplementationOnce(() => firstPlay.promise)
      .mockResolvedValueOnce(undefined);
    const pauseSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'pause')
      .mockImplementation(() => undefined);
    vi.stubGlobal(
      'requestAnimationFrame',
      vi.fn(() => 1)
    );
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    vi.spyOn(planner, 'buildPlaybackSegments').mockResolvedValue([]);
    const { engine } = createEngine();
    const coordinator = {
      abort: vi.fn(async () => undefined),
      remove: vi.fn(async () => undefined),
      appendInit: vi.fn(async () => undefined),
      appendWithWindow: vi.fn(async () => undefined),
      setDuration: vi.fn(async () => undefined),
      getBufferedRanges: vi.fn(() => []),
      dispose: vi.fn(),
    };
    Object.assign(engine as unknown as Record<string, unknown>, {
      doc: documentWithClip(),
      built: true,
      coordinator,
    });

    const play = engine.play();
    await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());
    const rebuild = engine.rebuild({ fromMs: 0 });

    await expect(play).rejects.toMatchObject({ name: 'AbortError' });
    await rebuild;
    expect(coordinator.abort).toHaveBeenCalledOnce();
    expect(playSpy).toHaveBeenCalledTimes(2);
    expect(pauseSpy).toHaveBeenCalledOnce();

    firstPlay.resolve();
    await Promise.resolve();
    expect(pauseSpy).toHaveBeenCalledOnce();
    engine.dispose();
  });

  it('settles load promptly when a URL provider never settles', async () => {
    vi.stubGlobal('MediaSource', MockMediaSource);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    const url = deferred<string>();
    const { engine } = createEngine({ get: () => url.promise });

    const load = engine.load(documentWithClip());
    await Promise.resolve();
    engine.dispose();

    await expect(load).rejects.toMatchObject({ name: 'AbortError' });
    url.resolve('https://example.test/late.mp4');
    await Promise.resolve();
    expect(MockMediaSource.instances).toHaveLength(0);
  });

  it('settles load promptly when a response body never settles', async () => {
    vi.stubGlobal('MediaSource', MockMediaSource);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    const body = deferred<ArrayBuffer>();
    let fetchSignal: AbortSignal | undefined;
    const fetchSpy = vi.fn((_url: string, options?: { signal?: AbortSignal }) => {
      fetchSignal = options?.signal;
      return Promise.resolve({ ok: true, arrayBuffer: () => body.promise } as Response);
    });
    vi.stubGlobal('fetch', fetchSpy);
    const { engine } = createEngine();

    const load = engine.load(documentWithClip());
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledOnce());
    engine.dispose();

    expect(fetchSignal?.aborted).toBe(true);
    await expect(load).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('settles load promptly when URL refresh never settles', async () => {
    vi.stubGlobal('MediaSource', MockMediaSource);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    const refresh = deferred<string>();
    const refreshSpy = vi.fn(() => refresh.promise);
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve({ ok: false, status: 403 } as Response))
    );
    const { engine } = createEngine({
      get: async () => 'https://example.test/expired.mp4',
      refresh: refreshSpy,
    });

    const load = engine.load(documentWithClip());
    await waitFor(() => expect(refreshSpy).toHaveBeenCalledOnce());
    engine.dispose();

    await expect(load).rejects.toMatchObject({ name: 'AbortError' });
  });
});
