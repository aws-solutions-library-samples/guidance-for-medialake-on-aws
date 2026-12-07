/**
 * A pipeline's `configuration.settings` as the pipelines API accepts it on write.
 *
 * `GET /pipelines/{id}` returns the stored settings, which can carry keys the
 * request model (`extra="forbid"`) refuses — `identity` (null on most pipelines)
 * and, on rows saved before it was removed, `autoStart`. Forwarding the object as
 * read would 400; sending nothing would reset every setting to the API defaults,
 * which is what a canvas Save used to do to a template's concurrency, retry and
 * timeout values. So a write carries exactly these keys, copied from what was read.
 *
 * What each setting does at deploy is documented on the backend's
 * `domain.models.PipelineSettings`.
 */

/** One state scope's limits in `settings.state.scopes`. */
export type PipelineStateScopeRequest = {
  ttlDays?: number;
  maxDocumentBytes?: number;
};

/** The scopes `settings.state` can enable; the trigger scope needs no entry. */
export const PIPELINE_STATE_SCOPES = ['pipeline', 'step', 'execution'] as const;
export type PipelineStateScopeName = (typeof PIPELINE_STATE_SCOPES)[number];

/**
 * `settings.state` — the pipeline's state store. Absent or `null` = no state. The
 * backend validates it (`PIPE_049`) and fills the defaults; see
 * `domain.state_settings` for what each field does.
 */
export type PipelineStateSettingsRequest = {
  epoch?: number;
  partitions?: number;
  groupKey?: string | null;
  /** Start origin kind → template, or `null` for groupless starts of that kind. */
  groupKeyByOrigin?: Record<string, string | null>;
  singleFlight?: boolean;
  scopes?: Partial<Record<PipelineStateScopeName, PipelineStateScopeRequest>>;
};

export type PipelineSettingsRequest = {
  /** How many times a step retries an unclassified failure (0–5). */
  retryAttempts?: number;
  /** The run deadline in seconds; `null` = none. */
  timeout?: number | null;
  /** The most runs in flight at once (1–1000). */
  maxConcurrentExecutions?: number;
  /** A branching pipeline runs independent steps in parallel stages. */
  parallelBranches?: boolean;
  /**
   * The state store. Carried like the others: a Save that dropped it would turn the
   * pipeline's state off on the next deploy.
   */
  state?: PipelineStateSettingsRequest | null;
};

export const PIPELINE_SETTINGS_REQUEST_FIELDS = [
  'retryAttempts',
  'timeout',
  'maxConcurrentExecutions',
  'parallelBranches',
  'state',
] as const satisfies readonly (keyof PipelineSettingsRequest)[];

/** The writable subset of `settings` (as read from the API), for a PATCH or POST. */
export function toPipelineSettingsRequest(
  settings: Record<string, unknown> | null | undefined
): PipelineSettingsRequest {
  const request: Record<string, unknown> = {};
  for (const key of PIPELINE_SETTINGS_REQUEST_FIELDS) {
    if (settings?.[key] !== undefined) request[key] = settings[key];
  }
  return request as PipelineSettingsRequest;
}
