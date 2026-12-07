import { waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DirectPreviewEngine } from '../lib/preview/direct-engine';
import { DiagnosticsBus } from '../lib/diagnostics';
import { createEmptyDocument, type EditorDocument } from '../lib/model';

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  const promise = new Promise<T>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}

function documentWithClip(startMs = 0): EditorDocument {
  return {
    ...createEmptyDocument(),
    assets: {
      asset: {
        id: 'asset',
        kind: 'video',
        source: 'remote',
        urlRef: 'asset-url',
        probeStatus: 'ready',
      },
    },
    tracks: {
      track: { id: 'track', kind: 'video', clipIds: ['clip'] },
    },
    clips: {
      clip: {
        id: 'clip',
        source: { kind: 'asset', assetId: 'asset' },
        trackId: 'track',
        startMs,
        endMs: startMs + 1_000,
        sourceInMs: 0,
        sourceOutMs: 1_000,
        playbackRate: 1,
      },
    },
    trackOrder: ['track'],
    durationMs: startMs + 1_000,
  };
}

function setup(urlProvider: { get: () => Promise<string>; refresh?: () => Promise<string> }) {
  const host = document.createElement('div');
  const onTimeUpdate = vi.fn();
  const onEnded = vi.fn();
  const onFatalError = vi.fn();
  const pauseSpy = vi
    .spyOn(HTMLMediaElement.prototype, 'pause')
    .mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
  const engine = new DirectPreviewEngine({
    host,
    urlProvider: {
      get: urlProvider.get,
      refresh: urlProvider.refresh ?? urlProvider.get,
    },
    diagnostics: new DiagnosticsBus(),
    onTimeUpdate,
    onEnded,
    onFatalError,
  });
  return { engine, host, pauseSpy, onTimeUpdate, onEnded, onFatalError };
}

describe('DirectPreviewEngine lifecycle', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  it('cancels metadata waits and removes their temporary listeners on dispose', async () => {
    const { engine, host, onTimeUpdate, onEnded, onFatalError } = setup({
      get: async () => 'https://example.test/asset.mp4',
    });
    await engine.load(documentWithClip());
    const video = host.querySelector('video')!;
    const removeListener = vi.spyOn(video, 'removeEventListener');

    const seek = engine.seek(0);
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    engine.dispose();

    await expect(seek).rejects.toThrow('cancelled');
    expect(removeListener).toHaveBeenCalledWith('loadedmetadata', expect.any(Function));
    expect(removeListener).toHaveBeenCalledWith('error', expect.any(Function));
    expect(host).toBeEmptyDOMElement();
    expect(onTimeUpdate).not.toHaveBeenCalled();
    expect(onEnded).not.toHaveBeenCalled();
    expect(onFatalError).not.toHaveBeenCalled();
  });

  it('pauses a play that resolves after disposal and emits no late callbacks', async () => {
    const playing = deferred();
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockImplementation(() => playing.promise);
    const { engine, host, onTimeUpdate, onEnded, onFatalError } = setup({
      get: async () => 'https://example.test/asset.mp4',
    });
    await engine.load(documentWithClip());

    const play = engine.play();
    const video = host.querySelector('video')!;
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());

    engine.dispose();
    await expect(play).rejects.toThrow('cancelled');

    playing.resolve();
    await Promise.resolve();

    expect(onTimeUpdate).not.toHaveBeenCalled();
    expect(onEnded).not.toHaveBeenCalled();
    expect(onFatalError).not.toHaveBeenCalled();
  });

  it('does not let an older play completion pause a newer successful play', async () => {
    const firstPlaying = deferred();
    const secondPlaying = deferred();
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockImplementationOnce(() => firstPlaying.promise)
      .mockImplementationOnce(() => secondPlaying.promise);
    const raf = vi.fn(() => 1);
    vi.stubGlobal('requestAnimationFrame', raf);
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine, host, pauseSpy } = setup({
      get: async () => 'https://example.test/asset.mp4',
    });
    await engine.load(documentWithClip());

    const first = engine.play();
    const firstResult = first.catch((error: unknown) => error);
    const video = host.querySelector('video')!;
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());

    const second = engine.play();
    await waitFor(() => expect(playSpy).toHaveBeenCalledTimes(2));
    secondPlaying.resolve();
    await second;
    firstPlaying.resolve();
    await expect(firstResult).resolves.toMatchObject({ name: 'AbortError' });

    expect(pauseSpy).not.toHaveBeenCalled();
    expect(raf).toHaveBeenCalledOnce();
    engine.dispose();
  });

  it('preserves desired playback when a pending play is superseded by seek', async () => {
    const playing = deferred();
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockImplementationOnce(() => playing.promise)
      .mockResolvedValueOnce(undefined);
    const raf = vi.fn(() => 1);
    vi.stubGlobal('requestAnimationFrame', raf);
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine, host, pauseSpy } = setup({
      get: async () => 'https://example.test/asset.mp4',
    });
    await engine.load(documentWithClip());

    const play = engine.play();
    const playResult = play.catch((error: unknown) => error);
    const video = host.querySelector('video')!;
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());

    const addListener = vi.spyOn(video, 'addEventListener');
    const seek = engine.seek(500);
    await waitFor(() =>
      expect(addListener).toHaveBeenCalledWith('seeked', expect.any(Function), { once: true })
    );
    video.dispatchEvent(new Event('seeked'));
    await seek;
    await expect(playResult).resolves.toMatchObject({ name: 'AbortError' });

    expect(playSpy).toHaveBeenCalledTimes(2);
    expect(pauseSpy).toHaveBeenCalledOnce();
    expect(raf).toHaveBeenCalledOnce();

    playing.resolve();
    await Promise.resolve();
    expect(pauseSpy).toHaveBeenCalledOnce();
    engine.dispose();
  });

  it('preserves desired playback when a pending play is superseded by rebuild', async () => {
    const playing = deferred();
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockImplementationOnce(() => playing.promise)
      .mockResolvedValueOnce(undefined);
    const raf = vi.fn(() => 1);
    vi.stubGlobal('requestAnimationFrame', raf);
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine, host, pauseSpy } = setup({
      get: async () => 'https://example.test/asset.mp4',
    });
    await engine.load(documentWithClip());

    const play = engine.play();
    const video = host.querySelector('video')!;
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await waitFor(() => expect(playSpy).toHaveBeenCalledOnce());

    const rebuild = engine.rebuild();
    await expect(play).rejects.toMatchObject({ name: 'AbortError' });
    await rebuild;

    expect(playSpy).toHaveBeenCalledTimes(2);
    expect(pauseSpy).not.toHaveBeenCalled();
    expect(raf).toHaveBeenCalledOnce();

    playing.resolve();
    await Promise.resolve();
    expect(pauseSpy).not.toHaveBeenCalled();
    engine.dispose();
  });

  it('resumes established playback after seek and rebuild', async () => {
    const playSpy = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
    vi.stubGlobal(
      'requestAnimationFrame',
      vi.fn(() => 1)
    );
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine, host } = setup({ get: async () => 'https://example.test/asset.mp4' });
    await engine.load(documentWithClip());

    const initialPlay = engine.play();
    const video = host.querySelector('video')!;
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await initialPlay;

    const seek = engine.seek(500);
    await Promise.resolve();
    video.dispatchEvent(new Event('seeked'));
    await seek;
    await engine.rebuild();

    expect(playSpy).toHaveBeenCalledTimes(3);
    engine.dispose();
  });

  it('settles a pending URL lookup when superseded by disposal', async () => {
    const url = deferred<string>();
    const { engine } = setup({ get: () => url.promise });
    await engine.load(documentWithClip());

    const seek = engine.seek(0);
    await Promise.resolve();
    engine.dispose();

    await expect(seek).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('clears current playback after play fails', async () => {
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockRejectedValue(new Error('decoder failed'));
    const raf = vi.fn(() => 1);
    vi.stubGlobal('requestAnimationFrame', raf);
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    const { engine, host, pauseSpy } = setup({
      get: async () => 'https://example.test/asset.mp4',
    });
    await engine.load(documentWithClip());

    const play = engine.play();
    const video = host.querySelector('video')!;
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await expect(play).rejects.toThrow('play() failed');
    await engine.rebuild();

    expect(playSpy).toHaveBeenCalledOnce();
    expect(pauseSpy).toHaveBeenCalled();
    expect(raf).not.toHaveBeenCalled();
    engine.dispose();
  });

  it('joins duplicate media errors into one URL refresh', async () => {
    const refresh = deferred<string>();
    const refreshSpy = vi.fn(() => refresh.promise);
    const { engine, host, onFatalError } = setup({
      get: async () => 'https://example.test/expired.mp4',
      refresh: refreshSpy,
    });
    await engine.load(documentWithClip());
    const video = host.querySelector('video')!;
    const initialSeek = engine.seek(0);
    await waitFor(() => expect(video.src).toBe('https://example.test/expired.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await initialSeek;

    video.dispatchEvent(new Event('error'));
    video.dispatchEvent(new Event('error'));
    expect(refreshSpy).toHaveBeenCalledOnce();
    refresh.resolve('https://example.test/refreshed.mp4');
    await waitFor(() => expect(video.src).toBe('https://example.test/refreshed.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await Promise.resolve();
    await Promise.resolve();
    await engine.rebuild();

    expect(refreshSpy).toHaveBeenCalledOnce();
    expect(onFatalError).not.toHaveBeenCalled();
    expect(video.src).toBe('https://example.test/refreshed.mp4');
    engine.dispose();
  });

  it('preserves the refresh allowance when a pending provider refresh is superseded', async () => {
    const firstRefresh = deferred<string>();
    const refreshSpy = vi
      .fn()
      .mockImplementationOnce(() => firstRefresh.promise)
      .mockResolvedValueOnce('https://example.test/refreshed.mp4');
    const { engine, host, onFatalError } = setup({
      get: async () => 'https://example.test/expired.mp4',
      refresh: refreshSpy,
    });
    await engine.load(documentWithClip());
    const video = host.querySelector('video')!;
    const initialSeek = engine.seek(0);
    await waitFor(() => expect(video.src).toBe('https://example.test/expired.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await initialSeek;

    video.dispatchEvent(new Event('error'));
    await waitFor(() => expect(refreshSpy).toHaveBeenCalledOnce());

    await engine.seek(0);
    await Promise.resolve();
    video.dispatchEvent(new Event('error'));
    await waitFor(() => expect(refreshSpy).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(video.src).toBe('https://example.test/refreshed.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await Promise.resolve();
    await Promise.resolve();

    firstRefresh.resolve('https://example.test/stale.mp4');
    await Promise.resolve();
    expect(video.src).toBe('https://example.test/refreshed.mp4');
    expect(onFatalError).not.toHaveBeenCalled();
    engine.dispose();
  });

  it('stops playback before reporting a current advance failure', async () => {
    const get = vi.fn().mockRejectedValue(new Error('URL unavailable'));
    const { engine, onFatalError, pauseSpy } = setup({ get });
    vi.spyOn(performance, 'now').mockReturnValueOnce(0).mockReturnValue(200);
    let nextId = 1;
    const frames = new Map<number, (time: number) => void>();
    vi.stubGlobal('requestAnimationFrame', (callback: (time: number) => void) => {
      const id = nextId;
      nextId += 1;
      frames.set(id, callback);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => frames.delete(id));
    await engine.load(documentWithClip(100));
    await engine.play();

    const frame = [...frames.values()][0]!;
    frames.clear();
    frame(200);
    await waitFor(() => expect(onFatalError).toHaveBeenCalledOnce());

    expect(pauseSpy).toHaveBeenCalled();
    expect(frames.size).toBe(0);
    engine.dispose();
  });

  it('settles a pending URL refresh on dispose without late mutation', async () => {
    const refresh = deferred<string>();
    const refreshSpy = vi.fn(() => refresh.promise);
    const { engine, host, onFatalError } = setup({
      get: async () => 'https://example.test/expired.mp4',
      refresh: refreshSpy,
    });
    await engine.load(documentWithClip());
    const video = host.querySelector('video')!;
    const seek = engine.seek(0);
    await waitFor(() => expect(video.src).toBe('https://example.test/expired.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await seek;
    video.dispatchEvent(new Event('error'));
    await waitFor(() => expect(refreshSpy).toHaveBeenCalledOnce());

    engine.dispose();
    refresh.resolve('https://example.test/late.mp4');
    await Promise.resolve();
    await Promise.resolve();

    expect(video).not.toHaveAttribute('src');
    expect(onFatalError).not.toHaveBeenCalled();
  });

  it('does not schedule another RAF while a boundary transition is still pending', async () => {
    const url = deferred<string>();
    const { engine, host } = setup({ get: () => url.promise });
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
    vi.spyOn(performance, 'now').mockReturnValueOnce(0).mockReturnValue(200);
    let nextId = 1;
    const frames = new Map<number, (time: number) => void>();
    vi.stubGlobal('requestAnimationFrame', (callback: (time: number) => void) => {
      const id = nextId;
      nextId += 1;
      frames.set(id, callback);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => frames.delete(id));
    await engine.load(documentWithClip(100));
    await engine.play();

    const firstFrame = [...frames.values()][0]!;
    frames.clear();
    firstFrame(200);
    await Promise.resolve();
    expect(frames.size).toBe(0);

    url.resolve('https://example.test/asset.mp4');
    const video = host.querySelector('video')!;
    await waitFor(() => expect(video.src).toBe('https://example.test/asset.mp4'));
    video.dispatchEvent(new Event('loadedmetadata'));
    await waitFor(() => expect(frames.size).toBe(1));

    engine.dispose();
  });
});
