import React, { useCallback, useEffect, useRef, useState } from 'react';
import ReactDOM from 'react-dom/client';
import { useI18n } from './i18n';
import App from './App.tsx';
import './index.css';
import './i18n/i18n';
import {
  createAuthProvider as createAuthProviderFromFactory,
  type IAuthProvider,
  CognitoAuthProvider,
  type CognitoProviderConfig,
} from './features/auth';
import { loadAwsConfig, type AwsExportsConfig } from './config/awsConfig';
import { initApiClientWithAuth } from './config/initApiClient';
import { logger } from './utils/logger';
import { installChunkReloadHandler } from './utils/chunkReload';
import { router } from './router';

/**
 * Create Cognito Auth Provider from AWS config
 *
 * @param awsConfig - Configuration loaded from aws-exports.json
 * @returns CognitoAuthProvider instance
 */
function createCognitoProvider(awsConfig: AwsExportsConfig): CognitoAuthProvider {
  const config: CognitoProviderConfig = {
    region: awsConfig.region,
    userPoolId: awsConfig.Auth.Cognito.userPoolId,
    userPoolClientId: awsConfig.Auth.Cognito.userPoolClientId,
    identityPoolId: awsConfig.Auth.Cognito.identityPoolId,
    // Thread the Hosted UI / OAuth block through so the Hosted UI sign-in flow
    // is active in deployed builds (without this, OAuth is inert).
    oauth: awsConfig.Auth.Cognito.oauth,
    tokenStorage: 'sessionStorage',
    refreshThresholdSeconds: 300,
  };

  logger.debug('[Auth] Cognito config loaded from aws-exports.json', {
    region: config.region,
    userPoolId: config.userPoolId ? `${config.userPoolId.substring(0, 15)}...` : 'NOT SET',
    userPoolClientId: config.userPoolClientId
      ? `${config.userPoolClientId.substring(0, 10)}...`
      : 'NOT SET',
    identityPoolId: config.identityPoolId ? 'SET' : 'NOT SET',
    oauth: config.oauth ? 'SET' : 'NOT SET',
  });

  return new CognitoAuthProvider(config);
}

/**
 * Create the Cognito auth provider.
 *
 * Cognito is the sole identity provider. Config is loaded from
 * `aws-exports.json` when available; otherwise the env-var factory is used
 * (local dev).
 *
 * @param awsConfig - Optional AWS config (from aws-exports.json)
 * @returns IAuthProvider instance
 */
function createAuthProvider(awsConfig?: AwsExportsConfig): IAuthProvider {
  logger.info('[Auth] Creating Cognito auth provider');

  // Prefer aws-exports.json config; fall back to the env-var factory.
  if (awsConfig) {
    return createCognitoProvider(awsConfig);
  }

  return createAuthProviderFromFactory();
}

/**
 * Initialize the API client with the auth provider
 *
 * @param authProvider - The initialized auth provider
 * @param apiEndpoint - API endpoint from aws-exports.json
 */
function setupApiClient(authProvider: IAuthProvider, apiEndpoint?: string): void {
  // Priority: env var > aws-exports.json > fallback to /v1 for CloudFront routing
  const baseUrl = import.meta.env.VITE_API_BASE_URL || apiEndpoint || '/v1';

  initApiClientWithAuth({
    authProvider,
    baseUrl,
    onAuthFailure: () => {
      // Could trigger navigation to login page
      logger.warn('[Root] Auth failure detected, user should re-authenticate');
    },
  });

  logger.info('[Root] API client configured', { baseUrl });
}

/**
 * Loading component shown while fetching configuration
 */
function LoadingScreen() {
  const { t } = useI18n('common');
  return (
    <div className="min-h-screen flex items-center justify-center bg-background">
      <div className="text-center">
        <div className="w-12 h-12 border-4 border-primary border-t-transparent rounded-full animate-spin mx-auto mb-4" />
        <p className="text-text-secondary">{t('LOADING.CONFIGURATION')}</p>
      </div>
    </div>
  );
}

/**
 * Error component shown when configuration fails to load
 */
function ConfigError({ error, onRetry }: { error: string; onRetry: () => void }) {
  const { t } = useI18n('common');
  return (
    <div className="min-h-screen flex items-center justify-center bg-background p-4">
      <div className="max-w-md text-center">
        <div className="w-16 h-16 bg-status-error-bg rounded-full flex items-center justify-center mx-auto mb-4">
          <svg
            className="w-8 h-8 text-status-error-text"
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z"
            />
          </svg>
        </div>
        <h1 className="text-xl font-semibold text-text mb-2">{t('ERRORS.CONFIGURATION_ERROR')}</h1>
        <p className="text-text-secondary mb-4">{error}</p>
        <button
          onClick={onRetry}
          className="px-4 py-2 bg-primary text-text-on-primary rounded-lg hover:bg-primary/90 transition-colors"
        >
          {t('ACTIONS.RETRY')}
        </button>
      </div>
    </div>
  );
}

/**
 * Root component that loads configuration and renders the app
 */
export function Root() {
  const [authProvider, setAuthProvider] = useState<IAuthProvider | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const bootstrapGenerationRef = useRef(0);
  const activeProviderRef = useRef<IAuthProvider | null>(null);

  const destroyProvider = useCallback(async (provider: IAuthProvider) => {
    try {
      await provider.destroy();
    } catch (destroyError) {
      logger.error('[Root] Failed to destroy stale auth provider', { error: destroyError });
    }
  }, []);

  // Bumped by a retry; each value is one load. The first load starts with `loading` true and
  // no error, a retry resets both before bumping.
  const [loadAttempt, setLoadAttempt] = useState(0);
  const loadConfig = useCallback(async () => {
    setLoading(true);
    setError(null);
    setLoadAttempt((attempt) => attempt + 1);
  }, []);

  useEffect(() => {
    const generation = bootstrapGenerationRef.current + 1;
    bootstrapGenerationRef.current = generation;

    void (async () => {
      let candidateProvider: IAuthProvider | null = null;

      try {
        // Cognito loads config from aws-exports.json (env fallback for local dev).
        const awsConfig = await loadAwsConfig();
        if (bootstrapGenerationRef.current !== generation) return;

        candidateProvider = createAuthProvider(awsConfig);
        logger.info('[Root] Using Cognito auth provider');

        // Initialize the unified API client with auth provider.
        setupApiClient(candidateProvider, awsConfig.API?.REST?.endpoint);
        if (bootstrapGenerationRef.current !== generation) {
          await destroyProvider(candidateProvider);
          return;
        }

        activeProviderRef.current = candidateProvider;
        setAuthProvider(candidateProvider);
      } catch (err) {
        if (candidateProvider && activeProviderRef.current !== candidateProvider) {
          await destroyProvider(candidateProvider);
        }
        if (bootstrapGenerationRef.current !== generation) return;

        const message = err instanceof Error ? err.message : 'Failed to load configuration';
        setError(message);
        logger.error('[Root] Failed to initialize auth', { error: err });
      } finally {
        if (bootstrapGenerationRef.current === generation) setLoading(false);
      }
    })();

    return () => {
      bootstrapGenerationRef.current += 1;
      const provider = activeProviderRef.current;
      activeProviderRef.current = null;
      if (provider) void destroyProvider(provider);
    };
  }, [destroyProvider, loadAttempt]);

  if (loading) {
    return <LoadingScreen />;
  }

  if (error || !authProvider) {
    return <ConfigError error={error || 'Unknown error'} onRetry={loadConfig} />;
  }

  return <App authProvider={authProvider} />;
}

/**
 * On a direct load of an asset page, fetch the matched routes' lazy chunks while the
 * config and the session are still loading (TanStack's own `loadRouteChunk`, which runs
 * no loader and needs no session). Fire-and-forget; the router loads anything that failed
 * here when it renders. The Omakase bundle is not warmed here: which asset this is is not
 * known yet, and the route loader warms it once it knows the asset is a video or a live
 * source (`warmAssetPlayback`).
 */
function warmAssetRoute(): void {
  const { pathname } = window.location;
  if (!pathname.startsWith('/assets/')) return;
  try {
    for (const route of router.getMatchedRoutes(pathname).matchedRoutes) {
      void router.loadRouteChunk(route).catch(() => undefined);
    }
  } catch (error) {
    logger.debug('[Root] Could not warm the asset route chunks', { error });
  }
}

// Recover from stale lazy-chunk references left over from a previous build
// (a deploy replaces content-hashed chunks and deletes the old ones, so an
// already-open session can request a chunk that no longer exists). Installed
// before render so a failure during initial hydration is caught too.
installChunkReloadHandler();
warmAssetRoute();

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>
);
