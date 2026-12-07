/**
 * The 3D viewer reads a same-origin /media/* model only once the media-session
 * cookies exist, and retries once behind the mint.
 *
 * Babylon fetches with XHR, which the media-session healer cannot re-request. On
 * the dev environment a GLB asset's detail page read its
 * /media/proxy model before the cookies were in place, the CloudFront edge
 * rejected it with 403, and the viewer stayed on "Failed to load 3D model".
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Asset } from '@/features/asset-detail/types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const session = vi.hoisted(() => ({ resolvers: [] as Array<() => void> }));
vi.mock('@/shared/api/mediaSession', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api/mediaSession')>();
  const mocked = {
    ...actual,
    whenMediaSessionReady: () =>
      new Promise<void>((resolve) => {
        session.resolvers.push(resolve);
      }),
  };
  return { ...mocked, whenMediaRetryIsWorthIt: () => mocked.whenMediaSessionReady() };
});

const loader = vi.hoisted(() => ({ importMesh: vi.fn() }));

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
  }
  class Engine {
    dispose() {}
    resize() {}
    runRenderLoop() {}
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
    SceneLoader: { ImportMeshAsync: loader.importMesh },
  };
});

import BabylonViewer from '../BabylonViewer';

const SIGNED = '/media/proxy/tenant/default/assets/a1/representations/r1/v1/model.glb';
const PRESIGNED = 'https://bucket.s3.amazonaws.com/model.glb?X-Amz-Signature=abc';
const FORBIDDEN = new Error(`Unable to load ${SIGNED}: LoadFileError: Error status: 403`);

function viewer(url: string) {
  return render(<BabylonViewer asset={{ id: 'a1', url, type: '3d' } as unknown as Asset} />);
}

const releaseMint = async () => {
  await act(async () => {
    session.resolvers.splice(0).forEach((r) => r());
  });
};

/** Wait until the viewer is parked on the mint, with no read sent yet. */
const waitForMintWait = () => waitFor(() => expect(session.resolvers.length).toBe(1));

beforeEach(() => {
  session.resolvers = [];
  loader.importMesh.mockReset();
  loader.importMesh.mockResolvedValue({ meshes: [] });
});

describe('BabylonViewer and the media-session cookies', () => {
  it('does not read a /media/* model until the cookies exist', async () => {
    viewer(SIGNED);
    await waitForMintWait();
    expect(loader.importMesh).not.toHaveBeenCalled();

    await releaseMint();
    await screen.findByRole('button', { name: 'PLAYER.RESET_VIEW' });
    expect(loader.importMesh).toHaveBeenCalledTimes(1);
    expect(loader.importMesh.mock.calls[0][2]).toBe(SIGNED);
  });

  it('retries a rejected read once behind the mint and shows the model', async () => {
    loader.importMesh.mockRejectedValueOnce(FORBIDDEN);
    viewer(SIGNED);
    await waitForMintWait();
    await releaseMint();

    // The 403 parks the viewer on the mint again instead of showing an error.
    await waitForMintWait();
    expect(loader.importMesh).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/403/)).toBeNull();

    await releaseMint();
    await screen.findByRole('button', { name: 'PLAYER.RESET_VIEW' });
    expect(loader.importMesh).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(/403/)).toBeNull();
  });

  it('shows the error when the retry fails too', async () => {
    loader.importMesh.mockRejectedValue(FORBIDDEN);
    viewer(SIGNED);
    await waitForMintWait();
    await releaseMint();
    await waitForMintWait();
    await releaseMint();

    expect(await screen.findByText(/Error status: 403/)).toBeTruthy();
    expect(loader.importMesh).toHaveBeenCalledTimes(2);
  });

  it('reads a presigned URL at once and does not retry it', async () => {
    loader.importMesh.mockRejectedValue(new Error('Error status: 403'));
    viewer(PRESIGNED);

    expect(await screen.findByText(/Error status: 403/)).toBeTruthy();
    expect(loader.importMesh).toHaveBeenCalledTimes(1);
    expect(session.resolvers).toHaveLength(0);
  });
});
