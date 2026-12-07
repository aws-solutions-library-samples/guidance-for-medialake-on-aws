import { StrictMode } from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => {
  const providerInstances: Array<{ destroy: ReturnType<typeof vi.fn> }> = [];

  class MockCognitoAuthProvider {
    destroy = vi.fn().mockResolvedValue(undefined);

    constructor() {
      providerInstances.push(this);
    }
  }

  return {
    providerInstances,
    MockCognitoAuthProvider,
    loadAwsConfig: vi.fn(),
    initApiClientWithAuth: vi.fn(),
    renderRoot: vi.fn(),
  };
});

vi.mock('react-dom/client', () => ({
  default: { createRoot: () => ({ render: mocks.renderRoot }) },
}));
vi.mock('./App.tsx', () => ({
  default: () => <div data-testid="app-ready" />,
}));
vi.mock('./i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('./features/auth', () => ({
  createAuthProvider: vi.fn(),
  CognitoAuthProvider: mocks.MockCognitoAuthProvider,
}));
vi.mock('./config/awsConfig', () => ({
  loadAwsConfig: mocks.loadAwsConfig,
}));
vi.mock('./config/initApiClient', () => ({
  initApiClientWithAuth: mocks.initApiClientWithAuth,
}));
vi.mock('./utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('./utils/chunkReload', () => ({ installChunkReloadHandler: vi.fn() }));
// The real router pulls in the whole route tree; the asset-route warm-up only needs its
// two lookups (and does nothing on this test's `/` path).
vi.mock('./router', () => ({
  router: { getMatchedRoutes: () => ({ matchedRoutes: [] }), loadRouteChunk: vi.fn() },
}));

import { Root } from './main';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => {
    resolve = complete;
  });
  return { promise, resolve };
}

const runtimeConfig = {
  region: 'us-east-1',
  Auth: {
    Cognito: {
      userPoolId: 'us-east-1_test',
      userPoolClientId: 'client-test',
      identityPoolId: 'us-east-1:identity-test',
    },
  },
  API: { REST: { endpoint: 'https://api.example.test/v1' } },
};

describe('Root bootstrap ownership', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.providerInstances.length = 0;
  });

  it('lets only the live StrictMode effect create and own an auth provider', async () => {
    const config = deferred<typeof runtimeConfig>();
    mocks.loadAwsConfig.mockReturnValue(config.promise);

    const view = render(
      <StrictMode>
        <Root />
      </StrictMode>
    );

    await waitFor(() => expect(mocks.loadAwsConfig).toHaveBeenCalledTimes(2));
    await act(async () => {
      config.resolve(runtimeConfig);
      await config.promise;
    });

    expect(await screen.findByTestId('app-ready')).toBeInTheDocument();
    expect(mocks.providerInstances).toHaveLength(1);
    expect(mocks.initApiClientWithAuth).toHaveBeenCalledOnce();
    expect(mocks.initApiClientWithAuth).toHaveBeenCalledWith(
      expect.objectContaining({ baseUrl: 'https://api.example.test/v1' })
    );

    view.unmount();
    await waitFor(() => expect(mocks.providerInstances[0].destroy).toHaveBeenCalledOnce());
  });
});
