/**
 * BabylonViewer lifecycle — the window `resize` listener must be owned by the
 * effect, not by the async init.
 *
 * Regression: the listener used to be added inside the async `initBabylon` and
 * its remover was the async function's return value — i.e. the resolved value
 * of a promise React never looks at. Every model load (mount, or `asset.url`
 * change) therefore leaked a `resize` handler bound to an engine that the
 * effect cleanup had already disposed.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import type { Asset } from '@/features/asset-detail/types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

// The media-session cookies are not under test here (see
// BabylonViewer.mediaSession.test.tsx); treat them as already minted.
vi.mock('@/shared/api/mediaSession', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api/mediaSession')>()),
  whenMediaSessionReady: () => Promise.resolve(),
  whenMediaRetryIsWorthIt: () => Promise.resolve(),
}));

interface FakeEngine {
  id: number;
  disposed: boolean;
  resize: ReturnType<typeof vi.fn>;
  dispose: () => void;
  runRenderLoop: () => void;
}

const engines: FakeEngine[] = [];

vi.mock('@babylonjs/loaders', () => ({}));

vi.mock('@babylonjs/core', () => {
  class Vector3 {
    constructor(
      public x = 0,
      public y = 0,
      public z = 0
    ) {}
    static Zero() {
      return new Vector3();
    }
    static Minimize(a: Vector3, b: Vector3) {
      return new Vector3(Math.min(a.x, b.x), Math.min(a.y, b.y), Math.min(a.z, b.z));
    }
    static Maximize(a: Vector3, b: Vector3) {
      return new Vector3(Math.max(a.x, b.x), Math.max(a.y, b.y), Math.max(a.z, b.z));
    }
    add(o: Vector3) {
      return new Vector3(this.x + o.x, this.y + o.y, this.z + o.z);
    }
    subtract(o: Vector3) {
      return new Vector3(this.x - o.x, this.y - o.y, this.z - o.z);
    }
    scale(s: number) {
      return new Vector3(this.x * s, this.y * s, this.z * s);
    }
  }
  class Engine {
    constructor() {
      const engine: FakeEngine = {
        id: engines.length,
        disposed: false,
        resize: vi.fn(),
        dispose() {
          engine.disposed = true;
        },
        runRenderLoop() {},
      };
      engines.push(engine);
      return engine as unknown as Engine;
    }
  }
  class Scene {
    imageProcessingConfiguration = { toneMappingEnabled: false, toneMappingType: 0 };
    clearColor: unknown = null;
    render() {}
    dispose() {}
  }
  class ArcRotateCamera {
    alpha = 0;
    beta = 0;
    radius = 0;
    target: unknown = null;
    wheelPrecision = 0;
    minZ = 0;
    attachControl() {}
  }
  class Light {
    intensity = 0;
  }
  return {
    Vector3,
    Engine,
    Scene,
    ArcRotateCamera,
    HemisphericLight: Light,
    DirectionalLight: Light,
    Color4: class {},
    ImageProcessingConfiguration: { TONEMAPPING_KHR_PBR_NEUTRAL: 2 },
    SceneLoader: { ImportMeshAsync: vi.fn(async () => ({ meshes: [] })) },
  };
});

import BabylonViewer from '../BabylonViewer';

function asset(url: string): Asset {
  return { id: 'a-1', url, name: 'model.glb', type: '3d' } as unknown as Asset;
}

/** Wait until `count` engines exist and the latest one has finished loading. */
async function waitForLoaded(count: number) {
  await waitFor(() => expect(engines.length).toBe(count));
  // The reset-view control only renders once the model import has resolved, so
  // this also covers the old code path that attached the listener late.
  await screen.findByRole('button', { name: 'PLAYER.RESET_VIEW' });
}

describe('BabylonViewer resize listener lifecycle', () => {
  beforeEach(() => {
    engines.length = 0;
  });

  it('stops resizing the engine after unmount', async () => {
    const { unmount } = render(<BabylonViewer asset={asset('/media/a.glb')} />);
    await waitForLoaded(1);

    window.dispatchEvent(new Event('resize'));
    expect(engines[0].resize).toHaveBeenCalledTimes(1);

    unmount();
    expect(engines[0].disposed).toBe(true);

    window.dispatchEvent(new Event('resize'));
    // A leaked handler would call resize() on the disposed engine.
    expect(engines[0].resize).toHaveBeenCalledTimes(1);
  });

  it('only resizes the live engine after the model URL changes', async () => {
    const { rerender, unmount } = render(<BabylonViewer asset={asset('/media/a.glb')} />);
    await waitForLoaded(1);

    rerender(<BabylonViewer asset={asset('/media/b.glb')} />);
    await waitForLoaded(2);
    expect(engines[0].disposed).toBe(true);

    window.dispatchEvent(new Event('resize'));
    expect(engines[0].resize).not.toHaveBeenCalled();
    expect(engines[1].resize).toHaveBeenCalledTimes(1);

    unmount();
  });
});
