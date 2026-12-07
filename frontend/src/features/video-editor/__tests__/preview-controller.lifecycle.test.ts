import { act } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PreviewController } from '../lib/preview/controller';
import { createEmptyDocument } from '../lib/model';
import type {
  PreviewEngine,
  PreviewEngineContext,
  PreviewEngineFactory,
} from '../lib/preview/engine';

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((complete, fail) => {
    resolve = complete;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function fakeEngine(overrides: Partial<PreviewEngine> = {}): PreviewEngine {
  return {
    load: vi.fn(async () => undefined),
    play: vi.fn(async () => undefined),
    pause: vi.fn(),
    seek: vi.fn(async () => undefined),
    setPlaybackRate: vi.fn(),
    rebuild: vi.fn(async () => undefined),
    getCurrentTimeMs: vi.fn(() => 0),
    getDurationMs: vi.fn(() => 1_000),
    dispose: vi.fn(),
    ...overrides,
  };
}

function documentAt(durationMs = 1_000) {
  return { ...createEmptyDocument(), durationMs };
}

function controller(factory: PreviewEngineFactory) {
  const instance = new PreviewController({
    urlProvider: { get: vi.fn(), refresh: vi.fn() },
    engines: { 'direct-clip': factory },
    capabilities: { mse: false, htmlVideo: true },
    rebuildDebounceMs: 20,
  });
  instance.attach(document.createElement('div'));
  return instance;
}

afterEach(() => {
  vi.useRealTimers();
});

describe('PreviewController lifecycle ordering', () => {
  it('disposes an engine whose load resolves after controller disposal without seeking or publishing', async () => {
    const loading = deferred();
    const engine = fakeEngine({ load: vi.fn(() => loading.promise) });
    const preview = controller(() => engine);
    const listener = vi.fn();
    preview.subscribe(listener);

    const load = preview.load(documentAt());
    preview.dispose();
    expect(engine.dispose).toHaveBeenCalledOnce();
    loading.resolve();
    await load;

    expect(engine.dispose).toHaveBeenCalledOnce();
    expect(engine.seek).not.toHaveBeenCalled();
    expect(preview.getState().status).toBe('idle');
    expect(listener).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'idle' }));
  });

  it('replaces a pending load immediately and activates only the latest document', async () => {
    const firstLoading = deferred();
    const firstEngine = fakeEngine({ load: vi.fn(() => firstLoading.promise) });
    const secondEngine = fakeEngine();
    const factory = vi.fn().mockReturnValueOnce(firstEngine).mockReturnValueOnce(secondEngine);
    const preview = controller(factory);
    const firstDocument = documentAt(1_000);
    const latestDocument = documentAt(2_000);

    const firstLoad = preview.load(firstDocument);
    preview.notifyDocumentChange(latestDocument);

    expect(firstEngine.dispose).toHaveBeenCalledOnce();
    await vi.waitFor(() => expect(preview.getState().status).toBe('ready'));
    expect(secondEngine.load).toHaveBeenCalledWith(latestDocument);

    firstLoading.resolve();
    await firstLoad;
    expect(firstEngine.dispose).toHaveBeenCalledOnce();
    expect(preview.getState()).toEqual(expect.objectContaining({ status: 'ready' }));
  });

  it('replaces an engine whose initial seek is still pending', async () => {
    const firstSeek = deferred();
    const firstEngine = fakeEngine({ seek: vi.fn(() => firstSeek.promise) });
    const secondEngine = fakeEngine();
    const factory = vi.fn().mockReturnValueOnce(firstEngine).mockReturnValueOnce(secondEngine);
    const preview = controller(factory);
    const firstLoad = preview.load(documentAt(1_000));
    await vi.waitFor(() => expect(firstEngine.seek).toHaveBeenCalledOnce());

    preview.notifyDocumentChange(documentAt(2_000));

    expect(firstEngine.dispose).toHaveBeenCalledOnce();
    await vi.waitFor(() => expect(preview.getState().status).toBe('ready'));
    firstSeek.resolve();
    await firstLoad;
    expect(firstEngine.dispose).toHaveBeenCalledOnce();
    expect(secondEngine.load).toHaveBeenCalledWith(expect.objectContaining({ durationMs: 2_000 }));
  });

  it('invalidates pending controller transport before a same-strategy rebuild cancels it', async () => {
    vi.useFakeTimers();
    const playing = deferred();
    const engine = fakeEngine({ play: vi.fn(() => playing.promise) });
    const preview = controller(() => engine);
    await preview.load(documentAt());

    const play = preview.play();
    preview.notifyDocumentChange(documentAt(2_000), { previewFromMs: 250 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    playing.reject(new DOMException('Preview operation cancelled', 'AbortError'));
    await play;

    expect(engine.rebuild).toHaveBeenCalledWith({ fromMs: 250 });
    expect(preview.getState().status).toBe('ready');
  });

  it('cannot leave the controller seeking when a rebuild supersedes the seek', async () => {
    vi.useFakeTimers();
    const seeking = deferred();
    const engine = fakeEngine({
      seek: vi
        .fn()
        .mockResolvedValueOnce(undefined)
        .mockImplementationOnce(() => seeking.promise),
      getCurrentTimeMs: vi.fn(() => 125),
    });
    const preview = controller(() => engine);
    await preview.load(documentAt());

    const seek = preview.seek(700);
    preview.notifyDocumentChange(documentAt(2_000), { previewFromMs: 250 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });

    expect(engine.rebuild).toHaveBeenCalledWith({ fromMs: 250 });
    expect(preview.getState()).toEqual(
      expect.objectContaining({ status: 'ready', currentTimeMs: 125 })
    );

    seeking.reject(new DOMException('Preview operation cancelled', 'AbortError'));
    await seek;
    expect(preview.getState().status).toBe('ready');
  });

  it('carries a newer seek through a still-pending play intent', async () => {
    const playing = deferred();
    const engine = fakeEngine({
      play: vi
        .fn()
        .mockImplementationOnce(() => playing.promise)
        .mockResolvedValueOnce(undefined),
    });
    const preview = controller(() => engine);
    await preview.load(documentAt());

    const olderPlay = preview.play();
    const seek = preview.seek(700);
    await seek;

    expect(engine.play).toHaveBeenCalledTimes(2);
    expect(preview.getState()).toEqual(
      expect.objectContaining({ status: 'playing', currentTimeMs: 700 })
    );

    playing.resolve();
    await olderPlay;
    expect(preview.getState()).toEqual(
      expect.objectContaining({ status: 'playing', currentTimeMs: 700 })
    );
  });

  it('invalidates an already-running rebuild as soon as a newer document arrives', async () => {
    vi.useFakeTimers();
    const firstRebuild = deferred();
    const engine = fakeEngine({
      rebuild: vi
        .fn()
        .mockImplementationOnce(() => firstRebuild.promise)
        .mockResolvedValue(undefined),
    });
    const preview = controller(() => engine);
    await preview.load(documentAt());

    preview.notifyDocumentChange(documentAt(2_000), { previewFromMs: 400 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    preview.notifyDocumentChange(documentAt(3_000), { previewFromMs: 700 });
    firstRebuild.reject(new DOMException('Cancelled', 'AbortError'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });

    expect(engine.rebuild).toHaveBeenNthCalledWith(1, { fromMs: 400 });
    expect(engine.rebuild).toHaveBeenNthCalledWith(2, { fromMs: 400 });
    expect(preview.getState().status).toBe('ready');
  });

  it('keeps a current play cancellation non-fatal', async () => {
    const engine = fakeEngine({
      play: vi.fn().mockRejectedValue(new DOMException('Cancelled', 'AbortError')),
    });
    const preview = controller(() => engine);
    const diagnosticsError = vi.spyOn(preview.diagnostics, 'error');
    await preview.load(documentAt());

    await preview.play();

    expect(preview.getState().status).toBe('ready');
    expect(preview.getState().lastError).toBeUndefined();
    expect(diagnosticsError).not.toHaveBeenCalled();
    expect(engine.dispose).not.toHaveBeenCalled();
  });

  it('restores ready state after a current seek cancellation', async () => {
    const engine = fakeEngine({
      seek: vi
        .fn()
        .mockResolvedValueOnce(undefined)
        .mockRejectedValueOnce(new DOMException('Cancelled', 'AbortError')),
      getCurrentTimeMs: vi.fn(() => 125),
    });
    const preview = controller(() => engine);
    const diagnosticsError = vi.spyOn(preview.diagnostics, 'error');
    await preview.load(documentAt());

    await preview.seek(700);

    expect(preview.getState()).toEqual(
      expect.objectContaining({ status: 'ready', currentTimeMs: 125 })
    );
    expect(preview.getState().lastError).toBeUndefined();
    expect(diagnosticsError).not.toHaveBeenCalled();
    expect(engine.dispose).not.toHaveBeenCalled();
  });

  it('does not let a pending play completion override a later pause', async () => {
    const playing = deferred();
    const engine = fakeEngine({ play: vi.fn(() => playing.promise) });
    const preview = controller(() => engine);
    await preview.load(documentAt());

    const play = preview.play();
    preview.pause();
    playing.resolve();
    await play;

    expect(engine.pause).toHaveBeenCalledOnce();
    expect(preview.getState().status).toBe('paused');
  });

  it('keeps the latest seek when an older seek completes late', async () => {
    const firstSeek = deferred();
    const engine = fakeEngine({
      seek: vi
        .fn()
        .mockResolvedValueOnce(undefined)
        .mockImplementationOnce(() => firstSeek.promise)
        .mockResolvedValueOnce(undefined),
    });
    const preview = controller(() => engine);
    await preview.load(documentAt());

    const first = preview.seek(100);
    const second = preview.seek(700);
    await second;
    firstSeek.resolve();
    await first;

    expect(preview.getState()).toEqual(
      expect.objectContaining({ status: 'ready', currentTimeMs: 700 })
    );
  });

  it('retains callbacks from the live engine across same-strategy rebuilds', async () => {
    vi.useFakeTimers();
    let context!: PreviewEngineContext;
    const engine = fakeEngine();
    const preview = controller((nextContext) => {
      context = nextContext;
      return engine;
    });
    await preview.load(documentAt());

    preview.notifyDocumentChange(documentAt(2_000), { previewFromMs: 400 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    context.onTimeUpdate(650);

    expect(engine.rebuild).toHaveBeenCalledWith({ fromMs: 400 });
    expect(preview.getState()).toEqual(
      expect.objectContaining({ durationMs: 1_000, currentTimeMs: 650 })
    );

    context.onEnded();
    expect(preview.getState()).toEqual(
      expect.objectContaining({ status: 'paused', currentTimeMs: 650 })
    );
  });
});
