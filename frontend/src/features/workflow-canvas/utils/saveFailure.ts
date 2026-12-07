/**
 * Why a save failed, in terms the canvas can show.
 *
 * The pipelines API refuses an invalid pipeline with
 * `{error: {code: "PIPE_VALIDATION_FAILED", message, details: [{code, message,
 * instanceId?}]}}`. This turns that into a short title, one line per problem
 * (prefixed with the node's LABEL, which is what the user sees, rather than its
 * alias, which is what the server knows), and the ids of the nodes involved so
 * the canvas can point at them.
 *
 * Anything that is not a validation failure falls back to the error's own
 * message, which is still better than the generic string it replaces.
 */

import { ApiError } from '@/shared/api';

export const VALIDATION_FAILED = 'PIPE_VALIDATION_FAILED';

export interface SaveProblem {
  code: string;
  /** The server's English message: the fallback when no template knows the code. */
  message: string;
  instanceId?: string;
  /** The setting it is about, dotted for a group child. */
  field?: string;
  /** Whether `field` is a node parameter or a step setting. */
  fieldScope?: 'parameter' | 'step';
  /** The values the message names, for the code's `ERRORS.<code>` template. */
  params?: Record<string, string | number>;
}

function asParams(raw: unknown): Record<string, string | number> | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const out: Record<string, string | number> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (typeof v === 'string' || typeof v === 'number') out[k] = v;
  }
  return Object.keys(out).length > 0 ? out : undefined;
}

export interface SaveFailure {
  /** Every problem the server reported, in its order. */
  problems: SaveProblem[];
  /** Node ids with at least one problem, in first-seen order. */
  nodeIds: string[];
  /** True when this is a validation refusal rather than, say, a 500. */
  isValidation: boolean;
  /** The server's own summary, for the non-validation case. */
  fallbackMessage?: string;
}

function asProblems(details: unknown): SaveProblem[] {
  if (!Array.isArray(details)) return [];
  return details.flatMap((d) => {
    if (!d || typeof d !== 'object') return [];
    const r = d as Record<string, unknown>;
    if (typeof r.message !== 'string') return [];
    return [
      {
        code: typeof r.code === 'string' ? r.code : '',
        message: r.message,
        instanceId: typeof r.instanceId === 'string' ? r.instanceId : undefined,
        // Read only when they have the expected shape: anything else is dropped, not guessed.
        field: typeof r.field === 'string' && r.field ? r.field : undefined,
        fieldScope:
          r.fieldScope === 'parameter' || r.fieldScope === 'step' ? r.fieldScope : undefined,
        params: asParams(r.params),
      },
    ];
  });
}

export function describeSaveFailure(error: unknown): SaveFailure {
  if (ApiError.isApiError(error) && (error.code as string) === VALIDATION_FAILED) {
    const problems = asProblems(error.details);
    const nodeIds: string[] = [];
    for (const p of problems) {
      if (p.instanceId && !nodeIds.includes(p.instanceId)) nodeIds.push(p.instanceId);
    }
    return {
      problems: problems.length > 0 ? problems : [{ code: '', message: error.message }],
      nodeIds,
      isValidation: true,
    };
  }
  const message =
    ApiError.isApiError(error) && !/^HTTP \d+ error$/.test(error.message)
      ? error.message
      : undefined;
  return { problems: [], nodeIds: [], isValidation: false, fallbackMessage: message };
}

/**
 * One display line per problem. The node's label leads, because the server's
 * message names the node by alias (`presign_2`) and the canvas shows labels
 * (`Resolve Audio (2)`).
 */
export function problemLines(
  failure: SaveFailure,
  labelFor: (instanceId: string) => string | undefined,
  t?: Translate
): string[] {
  return failure.problems.map((p) => {
    const label = p.instanceId ? labelFor(p.instanceId) : undefined;
    const message = t ? problemMessage(p, t) : p.message;
    return label ? `${label}: ${message}` : message;
  });
}

type Translate = (key: string, options?: Record<string, unknown>) => string;

/**
 * A server problem in the reader's language: the code's `ERRORS.<code>` template (for
 * PIPE_035, `ERRORS.PIPE_035.<rule>`) with the server's params, else the English message.
 */
export function problemMessage(
  p: Pick<SaveProblem, 'code' | 'message' | 'params'>,
  t: Translate
): string {
  if (!p.code || !p.params) return p.message;
  const rule = typeof p.params.rule === 'string' ? p.params.rule : undefined;
  const key = rule ? `ERRORS.${p.code}.${rule}` : `ERRORS.${p.code}`;
  const text = t(key, { ...p.params, defaultValue: '' });
  return text && text !== key ? text : p.message;
}
