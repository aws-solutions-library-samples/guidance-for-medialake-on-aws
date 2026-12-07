/**
 * validatePanel — what Save checks before it commits the draft.
 *
 * The checks the old NodeForm ran, against the draft's parameters:
 * - required now (`required`, or `required_when` true) and empty;
 * - type, bounds, length and pattern from the version's `config_schema` (the same Zod
 *   builder the form uses);
 * - a required integration reference left unbound;
 * - the cross-field rule in `nodeFieldConstraints.ts`, skipped for a parameter whose
 *   version derives it;
 * - a step reference in the PIPE_024 class (a PIPE_025 warning does not block).
 *
 * A parameter the panel does not show as a control (hidden, a fixed fact, derived) is
 * never the target of an error: nothing there can be corrected. Errors are keyed by the
 * top-level parameter name and ordered as the panel shows the parameters, so the error
 * summary and the first-invalid jump follow the page.
 */

import type { NodeFieldDescriptor } from '../../api/nodeTypes';
import { jsonSchemaToZod, type JSONSchema7 } from '../../utils/jsonSchemaToZod';
import { crossFieldConstraintErrors } from '../../utils/nodeFieldConstraints';
import { unboundRequiredIntegrationFields } from '../../utils/integrationReference';
import { manifestAwareT } from '../../utils/manifestText';
import { REFERENCE_PROBLEM_KEY, type ReferenceFinding } from '../../utils/referenceStatus';
import type { TierResult } from './parameterTiers';

type T = (key: string, opts?: Record<string, unknown>) => string;

export interface PanelProblem {
  /** The parameter it belongs to. */
  name: string;
  message: string;
}

export interface ValidatePanelInput {
  parameters: readonly NodeFieldDescriptor[];
  values: Record<string, unknown>;
  configSchema?: Record<string, unknown>;
  tiers: TierResult;
  findingsFor: (name: string) => readonly ReferenceFinding[];
  t: T;
}

/** Every problem, one per parameter (the first found wins), in the order the panel shows them. */
export function validatePanel({
  parameters,
  values,
  configSchema,
  tiers,
  findingsFor,
  t: rawT,
}: ValidatePanelInput): PanelProblem[] {
  const t = manifestAwareT(rawT);
  const byName = new Map(parameters.map((p) => [p.name, p]));
  const editable = (name: string) => {
    const kind = tiers.placements.get(name)?.kind;
    return kind === 'required' || kind === 'optional';
  };
  const found = new Map<string, string>();
  const add = (name: string, message: string) => {
    if (editable(name) && !found.has(name)) found.set(name, message);
  };

  for (const name of unboundRequiredIntegrationFields(parameters, values, (field) =>
    editable(field.name)
  )) {
    add(name, rawT('FORM.INTEGRATION_REFERENCE.REQUIRED'));
  }

  for (const [name, messageKey] of Object.entries(crossFieldConstraintErrors(values))) {
    if (!byName.get(name)?.derived) add(name, rawT(messageKey));
  }

  // Required now and empty: said in words, after the more specific integration and cross-field messages and ahead of the schema's.
  for (const [name, placement] of tiers.placements) {
    if (placement.kind === 'required' && !placement.satisfied) {
      add(
        name,
        rawT('NODE_PANEL.FIELD.REQUIRED_ERROR', { label: t(byName.get(name)?.label ?? name) })
      );
    }
  }

  for (const param of parameters) {
    const error = findingsFor(param.name).find((f) => f.severity === 'error');
    if (error) {
      add(
        param.name,
        rawT(`NODE_PANEL.REFERENCE.${REFERENCE_PROBLEM_KEY[error.problem]}`, {
          alias: error.alias,
          step: error.step,
        })
      );
    }
  }

  if (configSchema && Object.keys(configSchema).length > 0) {
    const result = jsonSchemaToZod(configSchema as JSONSchema7).safeParse(values);
    if (!result.success) {
      for (const issue of result.error.issues) {
        const top = issue.path[0];
        if (typeof top === 'string') add(top, issue.message);
      }
    }
  }

  // The panel's order: group by group, as tiers lists them.
  const order = tiers.groups.flatMap((g) => g.names);
  return order
    .filter((name) => found.has(name))
    .map((name) => ({ name, message: found.get(name)! }));
}

/** Step names are 1–60 characters; Reference names `[a-z0-9_]{1,32}`, unique in the pipeline. */
export const STEP_NAME_MAX = 60;
export const ALIAS_PATTERN = /^[a-z0-9_]{1,32}$/;
/** Keys of the step settings in problems and the control registry. */
export const STEP_LABEL_KEY = 'step:label';
export const STEP_ALIAS_KEY = 'step:alias';
export const STEP_TIMEOUT_KEY = 'step:timeoutSeconds';
export const STEP_COMPUTE_KEY = 'step:compute';
export const STEP_RETRIES_KEY = 'step:maxAttempts';
export const STEP_WAIT_KEY = 'step:intervalSeconds';
export const STEP_BACKOFF_KEY = 'step:backoffRate';
export const STEP_NOTE_KEY = 'step:note';

export const NOTE_MAX = 280;

export interface StepBounds {
  /** The most a step's time limit may be: 900 for a Lambda node, else unbounded. */
  maxTimeoutSeconds?: number;
}

function inRange(value: number | null | undefined, min: number, max: number): boolean {
  return (
    value === null ||
    value === undefined ||
    (Number.isInteger(value) && value >= min && value <= max)
  );
}

/** The Settings tab: Step name, Reference name, and the timing and note bounds (PIPE_037). */
export function validateStep(
  step: {
    label: string;
    alias: string;
    timeoutSeconds?: number | null;
    maxAttempts?: number | null;
    intervalSeconds?: number | null;
    note?: string | null;
  },
  otherAliases: readonly string[],
  t: T,
  bounds: StepBounds = {}
): PanelProblem[] {
  const problems: PanelProblem[] = [];
  const label = step.label.trim();
  if (label.length === 0 || label.length > STEP_NAME_MAX) {
    problems.push({ name: STEP_LABEL_KEY, message: t('NODE_PANEL.SETTINGS.STEP_NAME_ERROR') });
  }
  if (!ALIAS_PATTERN.test(step.alias)) {
    problems.push({ name: STEP_ALIAS_KEY, message: t('NODE_PANEL.SETTINGS.ALIAS_FORMAT') });
  } else if (otherAliases.includes(step.alias)) {
    problems.push({
      name: STEP_ALIAS_KEY,
      message: t('NODE_PANEL.SETTINGS.ALIAS_TAKEN', { alias: step.alias }),
    });
  }
  const maxTimeout = bounds.maxTimeoutSeconds ?? 365 * 24 * 3600;
  if (!inRange(step.timeoutSeconds, 1, maxTimeout)) {
    problems.push({
      name: STEP_TIMEOUT_KEY,
      message: t('NODE_PANEL.SETTINGS.TIMEOUT_RANGE', { min: 1, max: maxTimeout }),
    });
  }
  if (!inRange(step.maxAttempts, 0, 5)) {
    problems.push({ name: STEP_RETRIES_KEY, message: t('NODE_PANEL.SETTINGS.RETRIES_RANGE') });
  }
  if (!inRange(step.intervalSeconds, 1, 3600)) {
    problems.push({ name: STEP_WAIT_KEY, message: t('NODE_PANEL.SETTINGS.WAIT_RANGE') });
  }
  if ((step.note ?? '').length > NOTE_MAX) {
    problems.push({ name: STEP_NOTE_KEY, message: t('NODE_PANEL.SETTINGS.NOTE_TOO_LONG') });
  }
  return problems;
}
