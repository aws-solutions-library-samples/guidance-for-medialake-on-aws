import { describe, expect, it } from 'vitest';
import {
  applyProvisioningFrame,
  isProvisioningRefusal,
  provisioningPercent,
  provisioningRefusalKey,
  stepLabel,
  stepLabelKey,
  stepRows,
} from '../provisioning';
import type { Connector } from '../../types';

const t = (key: string, opts?: Record<string, unknown>) =>
  opts ? `${key}:${JSON.stringify(opts)}` : key;

describe('provisioningPercent', () => {
  it('counts the steps before the one in progress as done', () => {
    expect(provisioningPercent({ state: 'running', step: 1, totalSteps: 10 })).toBe(0);
    expect(provisioningPercent({ state: 'running', step: 6, totalSteps: 10 })).toBe(50);
    expect(provisioningPercent({ state: 'succeeded', step: 10, totalSteps: 10 })).toBe(100);
  });
});

describe('stepLabel', () => {
  it('maps a known key and reads an unknown one as Step N of M', () => {
    expect(stepLabel(t, 'ingestion_queue', 3, 9)).toBe(
      'CONNECTORS.PROVISIONING.STEPS.INGESTION_QUEUE'
    );
    expect(stepLabel(t, 'something_new', 4, 9)).toBe(
      'CONNECTORS.PROVISIONING.STEP_OF:{"step":4,"total":9}'
    );
    expect(stepLabel(t, undefined, 4, 9)).toContain('STEP_OF');
  });
});

describe('stepRows', () => {
  it('marks done, in progress and to do, with the contract-fixed keys at both ends', () => {
    const rows = stepRows(
      { state: 'running', step: 3, totalSteps: 8, stepKey: 'ingestion_queue' },
      { 2: 'dead_letter_queue' }
    );
    expect(rows.map((r) => r.mark)).toEqual([
      'done',
      'done',
      'current',
      'todo',
      'todo',
      'todo',
      'todo',
      'todo',
    ]);
    expect(rows.map((r) => r.key)).toEqual([
      'record',
      'dead_letter_queue',
      'ingestion_queue',
      undefined,
      undefined,
      'register',
      'connectivity',
      'finish',
    ]);
  });

  it('marks the step a failed run stopped on, and every step of a finished run done', () => {
    const failed = stepRows({ state: 'failed', step: 2, totalSteps: 5 });
    expect(failed.map((r) => r.mark)).toEqual(['done', 'failed', 'todo', 'todo', 'todo']);
    const done = stepRows({ state: 'succeeded', step: 5, totalSteps: 5 });
    expect(new Set(done.map((r) => r.mark))).toEqual(new Set(['done']));
  });
});

describe('applyProvisioningFrame', () => {
  const connector = {
    connectorId: 'c-1',
    status: 'provisioning',
    provisioning: { state: 'running', step: 1, totalSteps: 9, stepKey: 'record' },
  } as Connector;

  it('moves the step and keeps what the frame does not carry', () => {
    const next = applyProvisioningFrame(connector, { step: 2, stepKey: 'dead_letter_queue' });
    expect(next.provisioning).toMatchObject({ state: 'running', step: 2, totalSteps: 9 });
    expect(next.status).toBe('provisioning');
  });

  it('carries the status and the error of a failed run, and drops the error when it is not', () => {
    const failed = applyProvisioningFrame(connector, {
      status: 'error',
      state: 'failed',
      error: { code: 'X', message: 'broke' },
    });
    expect(failed.status).toBe('error');
    expect(failed.provisioning?.error).toEqual({ code: 'X', message: 'broke' });
    const retried = applyProvisioningFrame(failed, { status: 'provisioning', state: 'running' });
    expect(retried.provisioning?.error).toBeUndefined();
  });
});

describe('CONNECTOR_PROVISIONING', () => {
  it('is translated; any other refusal keeps the action’s own message', () => {
    expect(isProvisioningRefusal({ code: 'CONNECTOR_PROVISIONING' })).toBe(true);
    expect(provisioningRefusalKey({ code: 'CONNECTOR_PROVISIONING' }, 'X')).toBe(
      'CONNECTORS.PROVISIONING.REFUSED'
    );
    expect(provisioningRefusalKey({ code: 'OTHER' }, 'X')).toBe('X');
    expect(provisioningRefusalKey(new Error('x'), 'X')).toBe('X');
  });
});

describe('stepKeys', () => {
  const keys = ['record', 'worker_function_queues', 'poll_worker_role', 'register', 'finish'];

  it('names every step up front when the API lists them', () => {
    const rows = stepRows({ state: 'running', step: 2, totalSteps: 5, stepKeys: keys });
    expect(rows.map((r) => r.key)).toEqual(keys);
    expect(rows.map((r) => r.mark)).toEqual(['done', 'current', 'todo', 'todo', 'todo']);
  });

  it('keeps the listed steps when a later frame does not repeat them', () => {
    const connector = {
      connectorId: 'c1',
      status: 'provisioning',
      provisioning: { state: 'running', step: 1, totalSteps: 5, stepKeys: keys },
    } as unknown as Parameters<typeof applyProvisioningFrame>[0];
    const next = applyProvisioningFrame(connector, { state: 'running', step: 3 });
    expect(next.provisioning?.stepKeys).toEqual(keys);
    expect(next.provisioning?.step).toBe(3);
  });

  it('has a label for every plan step the platform runs', () => {
    for (const key of [
      'dead_letter_queue',
      'dlq_escalator',
      'ingestion_queue',
      's3_event_route',
      'queue_worker_role',
      'queue_worker_function',
      'queue_trigger',
      'bucket_event_notifications',
      'upload_cors',
      'error_alarm',
      'inventory',
      'worker_function_queues',
      'poll_worker_role',
      'poll_worker_function',
      'worker_functions',
      'tick_schedule',
    ]) {
      expect(stepLabelKey(key), key).toBeDefined();
    }
  });
});
