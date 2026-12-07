import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./logger', () => ({
  logger: { error: vi.fn(), warn: vi.fn() },
}));

type WriteMode = 'normal' | 'discard' | 'alter';

class FakeStorage implements Storage {
  private values = new Map<string, string>();
  failWrites = false;
  writeMode: WriteMode = 'normal';

  get length() {
    return this.values.size;
  }

  clear() {
    this.values.clear();
  }

  getItem(key: string) {
    return this.values.get(key) ?? null;
  }

  key(index: number) {
    return [...this.values.keys()][index] ?? null;
  }

  removeItem(key: string) {
    this.values.delete(key);
  }

  setItem(key: string, value: string) {
    if (this.failWrites) throw new Error('storage unavailable');
    if (this.writeMode === 'discard') return;
    this.values.set(key, this.writeMode === 'alter' ? `${value}-altered` : value);
  }
}

class FakeWindow extends EventTarget {
  location = {
    pathname: '/assets',
    href: 'https://example.test/assets?view=grid#selected',
    replace: vi.fn(),
  };
}

function preloadFailure() {
  const event = new Event('vite:preloadError', { cancelable: true });
  Object.defineProperty(event, 'payload', {
    value: new Error('Failed to fetch dynamically imported module'),
  });
  return event;
}

function rejectionFailure(reason: unknown) {
  const event = new Event('unhandledrejection', { cancelable: true });
  Object.defineProperty(event, 'reason', { value: reason });
  return event;
}

describe('chunk reload ownership', () => {
  const originalWindow = globalThis.window;
  const originalStorage = globalThis.sessionStorage;
  let fakeWindow: FakeWindow;
  let storage: FakeStorage;

  beforeEach(() => {
    vi.resetModules();
    fakeWindow = new FakeWindow();
    storage = new FakeStorage();
    vi.stubGlobal('window', fakeWindow);
    vi.stubGlobal('sessionStorage', storage);
  });

  afterEach(() => {
    vi.stubGlobal('window', originalWindow);
    vi.stubGlobal('sessionStorage', originalStorage);
    vi.restoreAllMocks();
  });

  it('installs each listener once across duplicate evaluation and preserves the destination', async () => {
    const addSpy = vi.spyOn(fakeWindow, 'addEventListener');
    const firstModule = await import('./chunkReload');
    firstModule.installChunkReloadHandler();
    firstModule.installChunkReloadHandler();

    vi.resetModules();
    const duplicateModule = await import('./chunkReload');
    duplicateModule.installChunkReloadHandler();
    duplicateModule.installChunkReloadHandler();

    const listenerTypes = addSpy.mock.calls.map(([type]) => type);
    expect(listenerTypes.filter((type) => type === 'vite:preloadError')).toHaveLength(1);
    expect(listenerTypes.filter((type) => type === 'unhandledrejection')).toHaveLength(1);
    expect(addSpy).toHaveBeenCalledTimes(2);

    const firstFailure = preloadFailure();
    fakeWindow.dispatchEvent(firstFailure);

    expect(firstFailure.defaultPrevented).toBe(true);
    expect(fakeWindow.location.replace).toHaveBeenCalledOnce();
    expect(fakeWindow.location.replace).toHaveBeenCalledWith(
      'https://example.test/assets?view=grid#selected'
    );

    const keys = Array.from({ length: storage.length }, (_, index) => storage.key(index));
    expect(keys).toHaveLength(1);
    expect(keys[0]).toContain(':/assets');
    expect(keys[0]).not.toContain('view=grid');

    fakeWindow.location.href = 'https://example.test/assets?view=list#other';
    const secondFailure = preloadFailure();
    fakeWindow.dispatchEvent(secondFailure);
    expect(secondFailure.defaultPrevented).toBe(false);
    expect(fakeWindow.location.replace).toHaveBeenCalledOnce();
  });

  it('grants one reload budget per pathname for the same build', async () => {
    const { installChunkReloadHandler } = await import('./chunkReload');
    installChunkReloadHandler();

    fakeWindow.dispatchEvent(preloadFailure());
    fakeWindow.location.pathname = '/review';
    fakeWindow.location.href = 'https://example.test/review?queue=mine#active';
    fakeWindow.dispatchEvent(preloadFailure());

    expect(fakeWindow.location.replace).toHaveBeenCalledTimes(2);
    expect(fakeWindow.location.replace).toHaveBeenLastCalledWith(
      'https://example.test/review?queue=mine#active'
    );
  });

  it('does not let a prior build guard consume the current build budget', async () => {
    storage.setItem('mlake-chunk-reload:previous-build:/assets', 'attempted');
    const { installChunkReloadHandler } = await import('./chunkReload');
    installChunkReloadHandler();

    fakeWindow.dispatchEvent(preloadFailure());

    expect(fakeWindow.location.replace).toHaveBeenCalledOnce();
    expect(storage.length).toBe(2);
  });

  it('recovers chunk-like unhandled rejections but leaves unrelated failures alone', async () => {
    const { installChunkReloadHandler } = await import('./chunkReload');
    installChunkReloadHandler();

    const unrelated = rejectionFailure(new Error('ordinary failure'));
    fakeWindow.dispatchEvent(unrelated);
    expect(unrelated.defaultPrevented).toBe(false);

    const chunkFailure = rejectionFailure(
      new Error('Failed to fetch dynamically imported module: /assets-old.js')
    );
    fakeWindow.dispatchEvent(chunkFailure);

    expect(chunkFailure.defaultPrevented).toBe(true);
    expect(fakeWindow.location.replace).toHaveBeenCalledOnce();
  });

  it('does not replace the document when the guard write throws', async () => {
    storage.failWrites = true;
    const { installChunkReloadHandler } = await import('./chunkReload');
    installChunkReloadHandler();

    const failure = preloadFailure();
    fakeWindow.dispatchEvent(failure);

    expect(failure.defaultPrevented).toBe(false);
    expect(fakeWindow.location.replace).not.toHaveBeenCalled();
  });

  it.each(['discard', 'alter'] as const)(
    'does not replace the document when sessionStorage silently %ss the guard',
    async (writeMode) => {
      storage.writeMode = writeMode;
      const { installChunkReloadHandler } = await import('./chunkReload');
      installChunkReloadHandler();

      const failure = preloadFailure();
      fakeWindow.dispatchEvent(failure);

      expect(failure.defaultPrevented).toBe(false);
      expect(fakeWindow.location.replace).not.toHaveBeenCalled();
    }
  );
});
