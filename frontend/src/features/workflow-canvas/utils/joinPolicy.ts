/**
 * Join policy helpers (backend `domain.join_policies`). Stored as
 * `configuration.join_policy`; the default, `all_success`, is never written, so a
 * pipeline that does not use join policies keeps its saved body byte-for-byte.
 */

export const JOIN_POLICY_KEY = 'join_policy';
export const DEFAULT_JOIN_POLICY = 'all_success';

export const JOIN_POLICIES = [
  { id: 'all_success', labelKey: 'NODE_PANEL.JOIN.ALL_SUCCESS' },
  { id: 'none_failed_min_one_success', labelKey: 'NODE_PANEL.JOIN.NONE_FAILED_MIN_ONE_SUCCESS' },
  { id: 'one_success', labelKey: 'NODE_PANEL.JOIN.ONE_SUCCESS' },
  { id: 'all_done', labelKey: 'NODE_PANEL.JOIN.ALL_DONE' },
] as const;

/** `configuration.on_failure` on a step with a failure output (backend `domain.failure_routes`). */
export const ON_FAILURE_KEY = 'on_failure';
export const DEFAULT_ON_FAILURE = 'fail';
export const ON_FAILURE_OPTIONS = [
  { id: 'fail', labelKey: 'NODE_PANEL.ON_FAILURE.FAIL' },
  { id: 'continue', labelKey: 'NODE_PANEL.ON_FAILURE.CONTINUE' },
] as const;

/** `values` with `on_failure` applied; the default (`fail`) is never written. */
export function withOnFailure(
  values: Record<string, unknown>,
  onFailure: string
): Record<string, unknown> {
  const rest = Object.fromEntries(Object.entries(values).filter(([key]) => key !== ON_FAILURE_KEY));
  return onFailure === DEFAULT_ON_FAILURE ? rest : { ...rest, [ON_FAILURE_KEY]: onFailure };
}

/** `values` with the policy applied: the default removes the key rather than writing it. */
export function withJoinPolicy(
  values: Record<string, unknown>,
  policy: string
): Record<string, unknown> {
  const rest = Object.fromEntries(
    Object.entries(values).filter(([key]) => key !== JOIN_POLICY_KEY)
  );
  return policy === DEFAULT_JOIN_POLICY ? rest : { ...rest, [JOIN_POLICY_KEY]: policy };
}
