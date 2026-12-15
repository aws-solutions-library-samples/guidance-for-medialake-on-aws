/**
 * Asynchronous connector creation, as the web app reads it.
 *
 * `POST /connectors` answers 202 and a worker builds the resources. The record's
 * `provisioning` block (and the `connector.provisioning` realtime frames) say which step
 * it is on; the step ids are stable keys that this module maps to message keys. A key it
 * does not know reads as "Step N of M".
 */
import type { Connector, ConnectorProvisioning, ProvisioningState } from '../types';

/** Step key → message key (`settings` namespace). */
export const PROVISIONING_STEP_LABELS: Readonly<Record<string, string>> = {
  record: 'CONNECTORS.PROVISIONING.STEPS.RECORD',
  dead_letter_queue: 'CONNECTORS.PROVISIONING.STEPS.DEAD_LETTER_QUEUE',
  dlq_escalator: 'CONNECTORS.PROVISIONING.STEPS.DLQ_ESCALATOR',
  ingestion_queue: 'CONNECTORS.PROVISIONING.STEPS.INGESTION_QUEUE',
  s3_event_route: 'CONNECTORS.PROVISIONING.STEPS.S3_EVENT_ROUTE',
  queue_worker_role: 'CONNECTORS.PROVISIONING.STEPS.QUEUE_WORKER_ROLE',
  queue_worker_function: 'CONNECTORS.PROVISIONING.STEPS.QUEUE_WORKER_FUNCTION',
  queue_trigger: 'CONNECTORS.PROVISIONING.STEPS.QUEUE_TRIGGER',
  bucket_event_notifications: 'CONNECTORS.PROVISIONING.STEPS.BUCKET_EVENT_NOTIFICATIONS',
  upload_cors: 'CONNECTORS.PROVISIONING.STEPS.UPLOAD_CORS',
  error_alarm: 'CONNECTORS.PROVISIONING.STEPS.ERROR_ALARM',
  inventory: 'CONNECTORS.PROVISIONING.STEPS.INVENTORY',
  worker_function_queues: 'CONNECTORS.PROVISIONING.STEPS.WORKER_FUNCTION_QUEUES',
  poll_worker_role: 'CONNECTORS.PROVISIONING.STEPS.POLL_WORKER_ROLE',
  poll_worker_function: 'CONNECTORS.PROVISIONING.STEPS.POLL_WORKER_FUNCTION',
  worker_functions: 'CONNECTORS.PROVISIONING.STEPS.WORKER_FUNCTIONS',
  tick_schedule: 'CONNECTORS.PROVISIONING.STEPS.TICK_SCHEDULE',
  register: 'CONNECTORS.PROVISIONING.STEPS.REGISTER',
  connectivity: 'CONNECTORS.PROVISIONING.STEPS.CONNECTIVITY',
  finish: 'CONNECTORS.PROVISIONING.STEPS.FINISH',
};

/** The step keys that always open and close a run, in order (the plan steps sit between). */
const FIRST_STEP_KEYS = ['record'] as const;
const LAST_STEP_KEYS = ['register', 'connectivity', 'finish'] as const;

/** Frames and refusals use this code while a connector is still being created. */
export const CONNECTOR_PROVISIONING_CODE = 'CONNECTOR_PROVISIONING';

/** The create is still being built. */
export function isProvisioning(connector: Pick<Connector, 'status'> | null | undefined): boolean {
  return connector?.status === 'provisioning';
}

/** The creation ended in failure (the record keeps `status: error` and the error block). */
export function hasProvisioningFailed(
  connector: Pick<Connector, 'provisioning'> | null | undefined
): boolean {
  return connector?.provisioning?.state === 'failed';
}

/** Whole percent of the steps reached, 0-100. */
export function provisioningPercent(
  provisioning: Pick<ConnectorProvisioning, 'step' | 'totalSteps' | 'state'>
): number {
  if (provisioning.state === 'succeeded') return 100;
  const total = Math.max(provisioning.totalSteps, 1);
  // `step` is the step in progress: the ones before it are done.
  const done = Math.max(Math.min(provisioning.step - 1, total), 0);
  return Math.round((done / total) * 100);
}

/** A step's key by its 1-based position, when the contract fixes it. */
function fixedStepKey(position: number, totalSteps: number): string | undefined {
  if (position >= 1 && position <= FIRST_STEP_KEYS.length) return FIRST_STEP_KEYS[position - 1];
  const fromEnd = totalSteps - position;
  if (fromEnd >= 0 && fromEnd < LAST_STEP_KEYS.length) {
    return LAST_STEP_KEYS[LAST_STEP_KEYS.length - 1 - fromEnd];
  }
  return undefined;
}

export type StepMark = 'done' | 'current' | 'todo' | 'failed';

export interface StepRow {
  position: number;
  /** The step's key, when known (fixed by the contract, or seen on a frame). */
  key?: string;
  mark: StepMark;
}

/**
 * One row per step. `stepKeys` names every step when the API sends it. Without it, the
 * first step and the last three are fixed by the contract, and a plan step in the middle
 * is known once it has been reached (`seen`: position → key).
 */
export function stepRows(
  provisioning: Pick<
    ConnectorProvisioning,
    'step' | 'totalSteps' | 'state' | 'stepKey' | 'stepKeys'
  >,
  seen: Readonly<Record<number, string>> = {}
): StepRow[] {
  const total = Math.max(provisioning.totalSteps, 1);
  const rows: StepRow[] = [];
  for (let position = 1; position <= total; position += 1) {
    const key =
      provisioning.stepKeys?.[position - 1] ??
      (position === provisioning.step && provisioning.stepKey
        ? provisioning.stepKey
        : (fixedStepKey(position, total) ?? seen[position]));
    let mark: StepMark;
    if (provisioning.state === 'succeeded') mark = 'done';
    else if (position < provisioning.step) mark = 'done';
    else if (position === provisioning.step)
      mark = provisioning.state === 'failed' ? 'failed' : 'current';
    else mark = 'todo';
    rows.push({ position, key, mark });
  }
  return rows;
}

/** The message key of a step, or undefined for a key this app does not know. */
export function stepLabelKey(key: string | undefined): string | undefined {
  return key ? PROVISIONING_STEP_LABELS[key] : undefined;
}

/** The `provisioning` block a realtime frame carries, applied over what a cache holds. */
export function applyProvisioningFrame(
  connector: Connector,
  frame: {
    status?: string;
    state?: ProvisioningState;
    step?: number;
    totalSteps?: number;
    stepKey?: string;
    stepKeys?: string[];
    updatedAt?: string;
    error?: { code: string; message: string };
  }
): Connector {
  const previous = connector.provisioning;
  const state = frame.state ?? previous?.state ?? 'running';
  const next: ConnectorProvisioning = {
    ...previous,
    state,
    step: frame.step ?? previous?.step ?? 1,
    totalSteps: frame.totalSteps ?? previous?.totalSteps ?? 1,
    stepKey: frame.stepKey ?? previous?.stepKey,
    stepKeys: frame.stepKeys ?? previous?.stepKeys,
    updatedAt: frame.updatedAt ?? previous?.updatedAt,
    error: state === 'failed' ? (frame.error ?? previous?.error) : undefined,
  };
  return {
    ...connector,
    ...(frame.status ? { status: frame.status as Connector['status'] } : {}),
    provisioning: next,
  };
}

/** Whether a failed request is the API refusing an action on a connector still being created. */
export function isProvisioningRefusal(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    (error as { code?: unknown }).code === CONNECTOR_PROVISIONING_CODE
  );
}

/**
 * The message key to show for a failed action: the "still being set up" copy for
 * `CONNECTOR_PROVISIONING`, the action's own `fallbackKey` for anything else.
 */
export function provisioningRefusalKey(error: unknown, fallbackKey: string): string {
  return isProvisioningRefusal(error) ? 'CONNECTORS.PROVISIONING.REFUSED' : fallbackKey;
}

type Translate = (key: string, opts?: Record<string, unknown>) => string;

/** The label of a step: its own, or "Step N of M" when the key is not one this app knows. */
export function stepLabel(
  t: Translate,
  key: string | undefined,
  position: number,
  total: number
): string {
  const labelKey = stepLabelKey(key);
  return labelKey ? t(labelKey) : t('CONNECTORS.PROVISIONING.STEP_OF', { step: position, total });
}

/** A fresh `Idempotency-Key` for a create: one per wizard open. */
export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}
