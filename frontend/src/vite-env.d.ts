/// <reference types="vite/client" />

/**
 * Type definitions for Vite environment variables
 *
 * The values come from the CDK stack outputs.
 */
interface ImportMetaEnv {
  // AWS Cognito Configuration
  readonly VITE_AWS_REGION: string;
  readonly VITE_COGNITO_USER_POOL_ID: string;
  readonly VITE_COGNITO_USER_POOL_CLIENT_ID: string;
  readonly VITE_COGNITO_IDENTITY_POOL_ID: string;

  // Token Storage Configuration
  readonly VITE_AUTH_TOKEN_STORAGE?: 'memory' | 'localStorage' | 'sessionStorage';
  readonly VITE_AUTH_ENCRYPTION_KEY?: string;
  readonly VITE_AUTH_REFRESH_THRESHOLD?: string;

  // OAuth Configuration (Optional)
  readonly VITE_COGNITO_OAUTH_DOMAIN?: string;
  readonly VITE_COGNITO_OAUTH_REDIRECT_SIGN_IN?: string;
  readonly VITE_COGNITO_OAUTH_REDIRECT_SIGN_OUT?: string;
  readonly VITE_COGNITO_OAUTH_SCOPES?: string;

  // Logging Configuration
  readonly VITE_LOG_LEVEL?: 'debug' | 'info' | 'warn' | 'error';
  readonly VITE_ENABLE_DEBUG_PANEL?: string;
  readonly VITE_LOG_REMOTE_ENDPOINT?: string;

  // API Configuration
  readonly VITE_API_BASE_URL?: string;
  /** X-Origin-Verify header value for local dev when API enforces it (get value from backend/Secrets Manager) */
  readonly VITE_ORIGIN_VERIFY_HEADER_VALUE?: string;

  // Deployment display name surfaced in the UI (e.g. "{friendly_name} Health").
  // Sourced from deployment config `friendly_name`; defaults to "Media Lake".
  readonly VITE_FRIENDLY_NAME?: string;

  // Debounce (ms) for UI inputs that drive a server fetch. Local-dev fallback for
  // `ui.debounceMs` in aws-exports.json; sourced from deployment config
  // `ui_debounce_ms`. Defaults to 300; `0` disables debouncing.
  readonly VITE_UI_DEBOUNCE_MS?: string;

  // Seconds into a video of the still shown before it plays. Local-dev fallback for
  // `ui.posterFrameSeconds` in aws-exports.json; sourced from deployment config
  // `poster_frame_seconds`. Defaults to 3; `0` shows the first frame.
  readonly VITE_POSTER_FRAME_SECONDS?: string;

  // Subjects one review may carry. Local-dev fallback for `ui.maxReviewSubjects` in
  // aws-exports.json; sourced from deployment config `max_review_subjects` (default 500).
  readonly VITE_MAX_REVIEW_SUBJECTS?: string;
  readonly VITE_ENTITY_TRASH_RETENTION_DAYS?: string;

  // Social reframing on or off. Local-dev fallback for `features.reframe` in
  // aws-exports.json; sourced from deployment config `reframe.enabled`. Only
  // `false` turns it off.
  readonly VITE_REFRAME_ENABLED?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
