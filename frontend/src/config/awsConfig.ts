/**
 * AWS Configuration Loader
 *
 * Implements a dual configuration strategy:
 * 1. Try to fetch aws-exports.json (for deployed environments)
 * 2. Fall back to environment variables (for local development)
 *
 * This allows runtime configuration in production while supporting
 * local development with environment variables from .env files.
 */

import { logger } from '@/utils/logger';

/**
 * AWS Exports configuration structure
 */
export interface AwsExportsConfig {
  region: string;
  Auth: {
    Cognito: {
      userPoolId: string;
      userPoolClientId: string;
      identityPoolId: string;
      /**
       * Hosted UI / OAuth (Authorization Code + PKCE) configuration.
       *
       * When present, it enables the Cognito Hosted UI sign-in flow. Must be
       * threaded into `createCognitoProvider()` so Hosted UI is active in
       * deployed builds — omitting it leaves Hosted UI inert.
       */
      oauth?: {
        /** Cognito Hosted UI domain, e.g. `your-domain.auth.us-east-1.amazoncognito.com`. */
        domain: string;
        /** Callback URL Cognito redirects to after sign-in (must match app-client Callback URLs). */
        redirectSignIn: string;
        /** URL Cognito redirects to after sign-out (must match app-client Logout URLs). */
        redirectSignOut: string;
        /** OAuth scopes to request (e.g. `openid`, `email`, `profile`). */
        scopes: string[];
      };
    };
  };
  API?: {
    REST?: {
      endpoint: string;
    };
  };
  /**
   * Human-readable deployment display name (e.g. "Media Lake"), sourced from
   * the deployment config `friendly_name`. Surfaced in the UI as "{friendlyName} Health".
   */
  friendlyName?: string;
  /**
   * UI timing knobs, sourced from deployment config so an operator can retune them
   * per deployment without a source rebuild.
   */
  ui?: {
    /**
     * Debounce in milliseconds applied to inputs that drive a server fetch (search
     * boxes, facet text fields). `0` disables debouncing.
     *
     * Deployment-tunable because the right value is a property of the deployment,
     * not of the component: a local stack next to its API wants it low, while a
     * deployment with a slow search tier or metered query costs wants it higher.
     * Absent or out of range → {@link DEFAULT_UI_DEBOUNCE_MS}.
     */
    debounceMs?: number;
    /**
     * Seconds into a video of the still frame shown before it plays (cards, grids, the
     * detail player). Looked up from the asset's scrub track at display time, so it can
     * be changed later without reprocessing anything. `0` shows the first frame; a video
     * shorter than this shows its last frame.
     * Absent or out of range → {@link DEFAULT_POSTER_FRAME_SECONDS}.
     */
    posterFrameSeconds?: number;
    /**
     * Subjects one review may carry (deploy-config `max_review_subjects`, segments plan
     * The API enforces it; the request picker reads it to offer no more.
     * Absent or out of range → {@link DEFAULT_MAX_REVIEW_SUBJECTS}.
     */
    maxReviewSubjects?: number;
    /**
     * Days a deleted entity stays in Trash (deploy-config `entities.trash.retention_days`).
     * Absent or out of range → {@link DEFAULT_ENTITY_TRASH_RETENTION_DAYS}.
     */
    entityTrashRetentionDays?: number;
  };
  /**
   * Deployment-level feature switches from the deployment config.
   */
  features?: {
    /**
     * Whether the deployment offers social reframing (deploy-config `reframe.enabled`).
     * Off: the asset page shows no Reframe button. Absent → on.
     */
    reframe?: boolean;
  };
  /**
   * Enabled enterprise-federation identity providers.
   *
   * Each entry names a Cognito identity provider the Hosted UI can route to
   * (`identity_provider=<name>`) plus a display label for the sign-in surface.
   * NEVER contains secrets. When empty/absent, the sign-in surface shows only
   * the default Cognito button (no regression). Populated from `aws-exports.json`
   * (deployed) or `VITE_COGNITO_FEDERATED_IDPS` (local dev).
   */
  federatedIdps?: FederatedIdp[];
}

/** A single enterprise-federation IdP option on the sign-in surface. */
export interface FederatedIdp {
  /** Cognito provider name the Hosted UI routes to (`identity_provider=<name>`). */
  name: string;
  /** Display label shown on the sign-in button. */
  label: string;
}

/** Fallback display name when no deployment friendly_name is configured. */
export const DEFAULT_FRIENDLY_NAME = 'Media Lake';

/**
 * Fallback debounce for server-fetch-driving inputs when the deployment sets none.
 *
 * 300ms is the value the app's search boxes were individually hardcoded to before
 * this became configurable, so an unconfigured deployment behaves exactly as before.
 */
export const DEFAULT_UI_DEBOUNCE_MS = 300;

/** Upper bound accepted for a configured debounce; mirrors the CDK config field. */
const MAX_UI_DEBOUNCE_MS = 5000;

/**
 * Fallback second of the still shown before a video plays, when the deployment sets none.
 * A first frame is usually a slate or a fade-in; a few seconds in is representative.
 */
export const DEFAULT_POSTER_FRAME_SECONDS = 3;

/** Upper bound accepted for the poster second; mirrors the CDK config field. */
const MAX_POSTER_FRAME_SECONDS = 3600;

/**
 * Coerce a configured debounce into a usable number of milliseconds.
 *
 * Returns `null` for anything unusable — non-numeric, negative, NaN, or past
 * {@link MAX_UI_DEBOUNCE_MS} — so the caller falls through to the next source
 * rather than applying a value that would break the input. A negative delay never
 * fires, and a multi-second one reads as a hung field rather than a deliberate
 * setting, so neither is worth honouring just because it was configured.
 *
 * Accepts a string because the local-dev source is a `VITE_*` env var, which is
 * always a string.
 */
export function parseUiDebounceMs(raw: unknown): number | null {
  // Only a number or a string can be a delay. Without this guard `Number([])`
  // is 0, so an empty array would be accepted as the real setting "don't
  // debounce" — a malformed config silently disabling every search box.
  if (typeof raw !== 'number' && typeof raw !== 'string') return null;
  // Trimmed before the emptiness check: `Number('   ')` is 0, so a whitespace-only
  // value would otherwise be accepted as the real setting "don't debounce" — the
  // same silent-disable the `Number([])` guard above exists to prevent.
  const source = typeof raw === 'string' ? raw.trim() : raw;
  if (source === '') return null;
  const value = typeof source === 'number' ? source : Number(source);
  if (!Number.isFinite(value)) return null;
  if (value < 0 || value > MAX_UI_DEBOUNCE_MS) return null;
  return Math.round(value);
}

/**
 * Coerce a configured poster second into whole seconds.
 *
 * Returns `null` for anything unusable — non-numeric, negative, NaN, blank, or past
 * {@link MAX_POSTER_FRAME_SECONDS} — so the caller falls through to the next source
 * rather than applying a value that would pick a nonsense frame. `0` is valid (the
 * first frame). Accepts a string because the local-dev source is a `VITE_*` env var.
 * The same blank-string and non-scalar guards as {@link parseUiDebounceMs}: without
 * them `Number('  ')` and `Number([])` are `0`, silently selecting the first frame.
 */
export function parsePosterFrameSeconds(raw: unknown): number | null {
  if (typeof raw !== 'number' && typeof raw !== 'string') return null;
  const source = typeof raw === 'string' ? raw.trim() : raw;
  if (source === '') return null;
  const value = typeof source === 'number' ? source : Number(source);
  if (!Number.isFinite(value)) return null;
  if (value < 0 || value > MAX_POSTER_FRAME_SECONDS) return null;
  return Math.floor(value);
}

/** Default review subject cap; mirrors the CDK `max_review_subjects` default. */
export const DEFAULT_MAX_REVIEW_SUBJECTS = 500;

/** Bounds accepted for the review subject cap; mirror the CDK config field. */
const MAX_REVIEW_SUBJECTS_BOUNDS = [1, 5000] as const;

/** Coerce a configured review subject cap; `null` when unusable (falls through). */
export function parseMaxReviewSubjects(raw: unknown): number | null {
  if (typeof raw !== 'number' && typeof raw !== 'string') return null;
  const source = typeof raw === 'string' ? raw.trim() : raw;
  if (source === '') return null;
  const value = typeof source === 'number' ? source : Number(source);
  if (!Number.isInteger(value)) return null;
  const [lo, hi] = MAX_REVIEW_SUBJECTS_BOUNDS;
  return value >= lo && value <= hi ? value : null;
}

/** Default entity Trash retention; mirrors the CDK `entities.trash.retention_days` default. */
export const DEFAULT_ENTITY_TRASH_RETENTION_DAYS = 30;

/** Coerce a configured Trash retention (1-3650 days); `null` when unusable. */
export function parseEntityTrashRetentionDays(raw: unknown): number | null {
  if (typeof raw !== 'number' && typeof raw !== 'string') return null;
  const source = typeof raw === 'string' ? raw.trim() : raw;
  if (source === '') return null;
  const value = typeof source === 'number' ? source : Number(source);
  return Number.isInteger(value) && value >= 1 && value <= 3650 ? value : null;
}

/**
 * Parse and validate a federated-IdP list.
 *
 * Accepts either a JSON string (env var / raw aws-exports value) or an
 * already-parsed array, and returns only well-formed `{name, label}` entries.
 * Never throws — malformed input yields an empty list so the login page always
 * renders (fail-safe to the default Cognito button).
 */
export function parseFederatedIdps(raw: unknown): FederatedIdp[] {
  let value: unknown = raw;
  if (typeof raw === 'string') {
    try {
      value = JSON.parse(raw);
    } catch {
      logger.warn('[AWS Config] Invalid federated-IdP JSON; ignoring');
      return [];
    }
  }
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((entry) => {
    if (!entry || typeof entry !== 'object') return [];
    const candidate = entry as { name?: unknown; label?: unknown };
    const name = typeof candidate.name === 'string' ? candidate.name.trim() : '';
    if (!name) return [];
    const label = typeof candidate.label === 'string' ? candidate.label.trim() : '';
    return [{ name, label: label || name }];
  });
}

/**
 * Cached configuration and the single in-flight load shared by concurrent callers.
 */
let cachedConfig: AwsExportsConfig | null = null;
let configLoadPromise: Promise<AwsExportsConfig> | null = null;
let configGeneration = 0;

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

function requiredString(value: unknown, path: string, source: string): string {
  if (typeof value !== 'string' || value.trim().length === 0) {
    throw new Error(`${source} missing required field: ${path}`);
  }
  return value.trim();
}

function optionalString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : undefined;
}

/** Normalize untrusted runtime JSON into the exact configuration consumed by the app. */
export function normalizeAwsConfig(raw: unknown, source: string): AwsExportsConfig {
  if (!isRecord(raw) || !isRecord(raw.Auth) || !isRecord(raw.Auth.Cognito)) {
    throw new Error(`${source} missing required field: Auth.Cognito`);
  }

  const cognito = raw.Auth.Cognito;
  const normalized: AwsExportsConfig = {
    region: requiredString(raw.region, 'region', source),
    Auth: {
      Cognito: {
        userPoolId: requiredString(cognito.userPoolId, 'Auth.Cognito.userPoolId', source),
        userPoolClientId: requiredString(
          cognito.userPoolClientId,
          'Auth.Cognito.userPoolClientId',
          source
        ),
        // Identity pools are optional for user-pool-only deployments. Preserve the
        // pre-normalization contract by representing an absent value as the same
        // empty string used by the environment fallback.
        identityPoolId: optionalString(cognito.identityPoolId) ?? '',
      },
    },
  };

  if (isRecord(cognito.oauth)) {
    const domain = optionalString(cognito.oauth.domain);
    const redirectSignIn = optionalString(cognito.oauth.redirectSignIn);
    const redirectSignOut = optionalString(cognito.oauth.redirectSignOut);
    const scopes = Array.isArray(cognito.oauth.scopes)
      ? cognito.oauth.scopes.filter(
          (scope): scope is string => typeof scope === 'string' && scope.trim().length > 0
        )
      : [];
    if (domain && redirectSignIn && redirectSignOut && scopes.length > 0) {
      normalized.Auth.Cognito.oauth = {
        domain,
        redirectSignIn,
        redirectSignOut,
        scopes: scopes.map((scope) => scope.trim()),
      };
    }
  }

  if (isRecord(raw.API) && isRecord(raw.API.REST)) {
    const endpoint = optionalString(raw.API.REST.endpoint);
    if (endpoint) normalized.API = { REST: { endpoint } };
  }

  const friendlyName = optionalString(raw.friendlyName);
  if (friendlyName) normalized.friendlyName = friendlyName;

  if (isRecord(raw.ui)) {
    const debounceMs = parseUiDebounceMs(raw.ui.debounceMs);
    const posterFrameSeconds = parsePosterFrameSeconds(raw.ui.posterFrameSeconds);
    const maxReviewSubjects = parseMaxReviewSubjects(raw.ui.maxReviewSubjects);
    const entityTrashRetentionDays = parseEntityTrashRetentionDays(raw.ui.entityTrashRetentionDays);
    if (
      debounceMs !== null ||
      posterFrameSeconds !== null ||
      maxReviewSubjects !== null ||
      entityTrashRetentionDays !== null
    ) {
      normalized.ui = {
        ...(debounceMs !== null ? { debounceMs } : {}),
        ...(posterFrameSeconds !== null ? { posterFrameSeconds } : {}),
        ...(maxReviewSubjects !== null ? { maxReviewSubjects } : {}),
        ...(entityTrashRetentionDays !== null ? { entityTrashRetentionDays } : {}),
      };
    }
  }

  if (isRecord(raw.features) && typeof raw.features.reframe === 'boolean') {
    normalized.features = { reframe: raw.features.reframe };
  }

  const federatedIdps = parseFederatedIdps(raw.federatedIdps);
  if (federatedIdps.length > 0) normalized.federatedIdps = federatedIdps;

  return normalized;
}

/**
 * Build AWS configuration from environment variables
 *
 * This is used as a fallback when aws-exports.json is not available
 * (e.g., in local development with Vite dev server).
 *
 * @returns AwsExportsConfig built from environment variables
 * @throws Error if required environment variables are missing
 */
function buildConfigFromEnv(): AwsExportsConfig {
  const region = import.meta.env.VITE_AWS_REGION;
  const userPoolId = import.meta.env.VITE_COGNITO_USER_POOL_ID;
  const userPoolClientId = import.meta.env.VITE_COGNITO_USER_POOL_CLIENT_ID;
  const identityPoolId = import.meta.env.VITE_COGNITO_IDENTITY_POOL_ID;
  const apiBaseUrl = import.meta.env.VITE_API_BASE_URL;

  // Validate required fields
  if (!region) {
    throw new Error('Missing required environment variable: VITE_AWS_REGION');
  }
  if (!userPoolId) {
    throw new Error('Missing required environment variable: VITE_COGNITO_USER_POOL_ID');
  }
  if (!userPoolClientId) {
    throw new Error('Missing required environment variable: VITE_COGNITO_USER_POOL_CLIENT_ID');
  }

  const config: AwsExportsConfig = {
    region,
    Auth: {
      Cognito: {
        userPoolId,
        userPoolClientId,
        identityPoolId: identityPoolId || '',
      },
    },
  };

  // Hosted UI / OAuth config (required for the Cognito Hosted UI sign-in flow).
  // Presence of the OAuth domain gates the whole block; redirect URLs must match
  // the app-client Callback/Logout URLs configured in the auth stack.
  const oauthDomain = import.meta.env.VITE_COGNITO_OAUTH_DOMAIN;
  if (oauthDomain) {
    config.Auth.Cognito.oauth = {
      domain: oauthDomain,
      redirectSignIn:
        import.meta.env.VITE_COGNITO_OAUTH_REDIRECT_SIGN_IN ||
        `${window.location.origin}/auth/callback`,
      redirectSignOut:
        import.meta.env.VITE_COGNITO_OAUTH_REDIRECT_SIGN_OUT || window.location.origin,
      scopes: (import.meta.env.VITE_COGNITO_OAUTH_SCOPES || 'openid,email,profile')
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean),
    };
  }

  // Add API endpoint if provided
  if (apiBaseUrl) {
    config.API = {
      REST: {
        endpoint: apiBaseUrl,
      },
    };
  }

  // Deployment display name (optional — falls back to the default at read time)
  const friendlyName = import.meta.env.VITE_FRIENDLY_NAME;
  if (friendlyName) {
    config.friendlyName = friendlyName;
  }

  // UI timing (optional). Only set when the value is usable, so a typo'd env var
  // leaves `getUiDebounceMs()` on its default rather than shipping a broken delay.
  const debounceMs = parseUiDebounceMs(import.meta.env.VITE_UI_DEBOUNCE_MS);
  const posterFrameSeconds = parsePosterFrameSeconds(import.meta.env.VITE_POSTER_FRAME_SECONDS);
  if (debounceMs !== null || posterFrameSeconds !== null) {
    config.ui = {
      ...(debounceMs !== null ? { debounceMs } : {}),
      ...(posterFrameSeconds !== null ? { posterFrameSeconds } : {}),
    };
  }

  // Enterprise-federation IdPs (optional, local dev). Parsed from a JSON array in
  // VITE_COGNITO_FEDERATED_IDPS (same {name,label} shape the deployed generator
  // emits). Malformed JSON is ignored so a bad env var never breaks the login page.
  const federatedIdpsRaw = import.meta.env.VITE_COGNITO_FEDERATED_IDPS;
  if (federatedIdpsRaw) {
    const parsed = parseFederatedIdps(federatedIdpsRaw);
    if (parsed.length > 0) {
      config.federatedIdps = parsed;
    }
  }

  return config;
}

/**
 * Fetch AWS configuration with fallback strategy
 *
 * Strategy:
 * 1. Try to fetch /aws-exports.json (works in deployed S3/CloudFront)
 * 2. If 404, fall back to environment variables (works in local dev)
 *
 * @returns Promise<AwsExportsConfig> The AWS configuration
 * @throws Error if configuration cannot be loaded from either source
 */
async function loadAwsConfigUncached(): Promise<AwsExportsConfig> {
  try {
    // The first read uses the default cache mode so the `<link rel="preload">` the build
    // puts in index.html can answer it: a `no-cache` fetch sends `Cache-Control:
    // max-age=0`, and Chrome does not hand a preload to a request whose headers differ.
    // Anything but a 2xx is read again with `no-cache`, which keeps the guard against a
    // stale 403 cached during a CDN race at deploy.
    let response = await fetch('/aws-exports.json');
    if (!response.ok) response = await fetch('/aws-exports.json', { cache: 'no-cache' });
    const text = await response.text();

    // Dev servers (e.g. Vite) often return 200 + index.html for unknown routes (SPA fallback).
    // If we got HTML instead of JSON, treat as "config not available" and use env.
    const looksLikeHtml = text.length > 0 && text.trim().toLowerCase().startsWith('<');
    const isOkWithJson = response.ok && !looksLikeHtml;

    if (isOkWithJson) {
      let rawConfig: unknown;
      try {
        rawConfig = JSON.parse(text) as unknown;
      } catch (parseError) {
        logger.warn(
          '[AWS Config] Invalid JSON in aws-exports.json response, using environment variables',
          {
            error: parseError,
          }
        );
        return normalizeAwsConfig(buildConfigFromEnv(), 'environment variables');
      }
      const config = normalizeAwsConfig(rawConfig, 'aws-exports.json');

      logger.info('[AWS Config] Loaded from aws-exports.json (deployed environment)', {
        source: 'aws-exports.json',
        region: config.region,
        userPoolId: config.Auth.Cognito.userPoolId
          ? `${config.Auth.Cognito.userPoolId.substring(0, 15)}...`
          : 'NOT SET',
        userPoolClientId: config.Auth.Cognito.userPoolClientId
          ? `${config.Auth.Cognito.userPoolClientId.substring(0, 10)}...`
          : 'NOT SET',
        identityPoolId: config.Auth.Cognito.identityPoolId ? 'SET' : 'NOT SET',
        apiEndpoint: config.API?.REST?.endpoint ? 'SET' : 'NOT SET',
      });

      return config;
    }

    // 404 or SPA fallback (HTML): fall back to environment variables
    if (response.status === 404 || looksLikeHtml) {
      if (looksLikeHtml) {
        logger.info(
          '[AWS Config] Received HTML instead of JSON (dev SPA fallback), using environment variables'
        );
      } else {
        logger.info(
          '[AWS Config] aws-exports.json not found, falling back to environment variables (local development)'
        );
      }

      const config = normalizeAwsConfig(buildConfigFromEnv(), 'environment variables');

      logger.info('[AWS Config] Loaded from environment variables (local development)', {
        source: 'environment variables',
        region: config.region,
        userPoolId: config.Auth.Cognito.userPoolId
          ? `${config.Auth.Cognito.userPoolId.substring(0, 15)}...`
          : 'NOT SET',
        userPoolClientId: config.Auth.Cognito.userPoolClientId
          ? `${config.Auth.Cognito.userPoolClientId.substring(0, 10)}...`
          : 'NOT SET',
        identityPoolId: config.Auth.Cognito.identityPoolId ? 'SET' : 'NOT SET',
        apiEndpoint: config.API?.REST?.endpoint ? 'SET' : 'NOT SET',
      });

      return config;
    }

    // Other errors (network issues, etc.)
    throw new Error(`Failed to load aws-exports.json: ${response.status} ${response.statusText}`);
  } catch (error) {
    // If fetch fails completely (network error), try environment variables as last resort
    if (error instanceof TypeError && error.message.includes('fetch')) {
      logger.warn(
        '[AWS Config] Network error fetching aws-exports.json, trying environment variables'
      );
      try {
        const config = normalizeAwsConfig(buildConfigFromEnv(), 'environment variables');

        logger.info('[AWS Config] Loaded from environment variables after network error', {
          source: 'environment variables (fallback)',
        });

        return config;
      } catch (envError) {
        logger.error(
          '[AWS Config] Failed to load from both aws-exports.json and environment variables',
          {
            fetchError: error,
            envError,
          }
        );
        const configError = new Error(
          'Failed to load AWS configuration from aws-exports.json and environment variables. ' +
            'Ensure either aws-exports.json is available or environment variables are set.'
        );
        (configError as Error & { cause?: unknown }).cause = envError;
        throw configError;
      }
    }

    logger.error('[AWS Config] Error loading configuration', { error });
    throw error;
  }
}

/** Load, normalize, and cache configuration with one shared concurrent flight. */
export function loadAwsConfig(): Promise<AwsExportsConfig> {
  if (cachedConfig) return Promise.resolve(cachedConfig);
  if (configLoadPromise) return configLoadPromise;

  const generation = configGeneration;
  const flight = loadAwsConfigUncached()
    .then((config) => {
      if (generation === configGeneration) cachedConfig = config;
      return config;
    })
    .finally(() => {
      if (configLoadPromise === flight) configLoadPromise = null;
    });
  configLoadPromise = flight;
  return flight;
}

/**
 * Get the cached AWS configuration
 *
 * @returns The cached configuration or null if not loaded
 */
export function getAwsConfig(): AwsExportsConfig | null {
  return cachedConfig;
}

/**
 * Get the deployment display name ("friendly name").
 *
 * Resolution order:
 * 1. `friendlyName` from the loaded runtime config (aws-exports.json, deployed environments)
 * 2. `VITE_FRIENDLY_NAME` build-time env var (local development)
 * 3. {@link DEFAULT_FRIENDLY_NAME} ("Media Lake")
 *
 * Reads the synchronously-cached config, so it is safe to call during render
 * once configuration has loaded (e.g. after authentication bootstrap).
 *
 * @returns The configured display name, never empty.
 */
export function getFriendlyName(): string {
  return cachedConfig?.friendlyName || import.meta.env.VITE_FRIENDLY_NAME || DEFAULT_FRIENDLY_NAME;
}

/**
 * Get the configured debounce (ms) for inputs that drive a server fetch.
 *
 * Resolution order:
 * 1. `ui.debounceMs` from the loaded runtime config (aws-exports.json, deployed)
 * 2. `VITE_UI_DEBOUNCE_MS` build-time env var (local development)
 * 3. {@link DEFAULT_UI_DEBOUNCE_MS} (300)
 *
 * Each source is validated independently by {@link parseUiDebounceMs}, so an
 * unusable deployed value falls through to the env var and then to the default
 * instead of disabling every search box in the app.
 *
 * Reads the synchronously-cached config. Callers resolve it per render rather than
 * capturing it at module load, so a debounce read before config load still picks up
 * the deployed value on a later render.
 */
export function getUiDebounceMs(): number {
  return (
    parseUiDebounceMs(cachedConfig?.ui?.debounceMs) ??
    parseUiDebounceMs(import.meta.env.VITE_UI_DEBOUNCE_MS) ??
    DEFAULT_UI_DEBOUNCE_MS
  );
}

/**
 * Get the configured second of the still shown before a video plays.
 *
 * Resolution order:
 * 1. `ui.posterFrameSeconds` from the loaded runtime config (aws-exports.json, deployed)
 * 2. `VITE_POSTER_FRAME_SECONDS` build-time env var (local development)
 * 3. {@link DEFAULT_POSTER_FRAME_SECONDS} (3)
 *
 * Each source is validated independently by {@link parsePosterFrameSeconds}, so an
 * unusable deployed value falls through to the env var and then the default. Reads the
 * synchronously-cached config; callers resolve it per render rather than at module load.
 */
export function getPosterFrameSeconds(): number {
  return (
    parsePosterFrameSeconds(cachedConfig?.ui?.posterFrameSeconds) ??
    parsePosterFrameSeconds(import.meta.env.VITE_POSTER_FRAME_SECONDS) ??
    DEFAULT_POSTER_FRAME_SECONDS
  );
}

/**
 * The review subject cap (deploy-config `max_review_subjects`).
 *
 * Resolution order: `ui.maxReviewSubjects` from the loaded runtime config, then the
 * `VITE_MAX_REVIEW_SUBJECTS` build variable (local development), then
 * {@link DEFAULT_MAX_REVIEW_SUBJECTS}. The API is authoritative; this only lets the UI
 * offer no more than it will accept.
 */
export function getMaxReviewSubjects(): number {
  return (
    parseMaxReviewSubjects(cachedConfig?.ui?.maxReviewSubjects) ??
    parseMaxReviewSubjects(import.meta.env.VITE_MAX_REVIEW_SUBJECTS) ??
    DEFAULT_MAX_REVIEW_SUBJECTS
  );
}

/** Days a deleted entity stays in Trash: runtime config, then the build variable, then 30. */
export function getEntityTrashRetentionDays(): number {
  return (
    parseEntityTrashRetentionDays(cachedConfig?.ui?.entityTrashRetentionDays) ??
    parseEntityTrashRetentionDays(import.meta.env.VITE_ENTITY_TRASH_RETENTION_DAYS) ??
    DEFAULT_ENTITY_TRASH_RETENTION_DAYS
  );
}

/**
 * Whether the deployment offers social reframing (deploy-config `reframe.enabled`).
 *
 * Resolution order: `features.reframe` from the loaded runtime config, then the
 * `VITE_REFRAME_ENABLED` build variable (local development, only `false` turns it
 * off), then on.
 */
export function isReframeEnabled(): boolean {
  const configured = cachedConfig?.features?.reframe;
  if (typeof configured === 'boolean') return configured;
  return import.meta.env.VITE_REFRAME_ENABLED?.trim().toLowerCase() !== 'false';
}

/** The same-origin proxy path serving the entity-view basemap style descriptor. */
export const MAP_STYLE_PROXY_URL = '/v1/entities/maps/style-descriptor';

/**
 * The entity-view basemap style URL (the same-origin proxy path), or `null` when
 * the map is explicitly turned off.
 *
 * **A CONSTANT, not configuration.** The style and tiles are served by the
 * entities API's own `/v1/entities/maps/*` proxy — deployed with the API itself,
 * same-origin, identical on every deployment, and authenticated by the standard
 * Cognito Bearer token — so there is nothing deployment-specific for the browser
 * to learn: no map name (the proxy resolves it server-side from its own
 * environment), no region, no key. On a deployment whose backend lacks the
 * basemap, the one style fetch fails and `MapTile` falls back to the card's
 * placeholder (no broken canvas, no retry storm — the style cache drops rejected
 * promises). Failing soft is what makes always-on safe.
 *
 * This RETIRED the `maps` block in `aws-exports.json`. That block was designed
 * for a browser that called Amazon Location directly and genuinely needed
 * per-deployment facts (map name, region, credentials); the proxy design removed
 * every one of them, and the block decayed into a boolean in a JSON costume —
 * one whose emission depended on a CloudFormation custom resource re-running, so
 * long-lived deployments kept a pre-feature `aws-exports.json` and the map
 * stayed silently disabled platform-wide even though basemap, proxy, and
 * frontend had all shipped. A constant transported through SSM → Lambda env →
 * generated JSON → runtime fetch is a constant with four places to go stale.
 *
 * The one opt-out: `VITE_MAP_ENABLED === 'false'` (build-time env var), a local
 * kill switch for offline dev where even the single failed probe is noise.
 */
export function getMapStyleUrl(): string | null {
  return import.meta.env.VITE_MAP_ENABLED === 'false' ? null : MAP_STYLE_PROXY_URL;
}

/**
 * Clear the cached configuration (useful for testing)
 */
export function clearAwsConfigCache(): void {
  cachedConfig = null;
  configLoadPromise = null;
  configGeneration += 1;
}
