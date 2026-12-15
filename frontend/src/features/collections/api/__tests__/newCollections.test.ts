import { beforeEach, describe, expect, it } from 'vitest';
import { ApiError } from '@/shared/api';
import {
  SETTING_UP_WINDOW_MS,
  clearCreatedCollections,
  isSettingUp,
  markCollectionCreated,
  retryWhileSettingUp,
  settingUpDelay,
} from '../newCollections';

const refusal = (status: number) =>
  new ApiError({
    status,
    error: { code: 'FORBIDDEN', message: 'no', correlationId: 'x', timestamp: '' },
  } as never);

beforeEach(() => clearCreatedCollections());

describe('collections just created', () => {
  it('knows only the ids this client created, and only for the window', () => {
    markCollectionCreated('c1', 1000);
    expect(isSettingUp('c1', 1000 + SETTING_UP_WINDOW_MS)).toBe(true);
    expect(isSettingUp('other', 1000)).toBe(false);
    expect(isSettingUp('c1', 1000 + SETTING_UP_WINDOW_MS + 1)).toBe(false);
    expect(isSettingUp(null)).toBe(false);
  });

  it('retries a 403 or 404 of a collection that is setting up, however often', () => {
    markCollectionCreated('c1');
    const retry = retryWhileSettingUp('c1', () => false);
    expect(retry(0, refusal(403))).toBe(true);
    expect(retry(7, refusal(404))).toBe(true);
  });

  it('leaves every other refusal to the normal rule', () => {
    markCollectionCreated('c1');
    const normal = (count: number) => count < 1;
    expect(retryWhileSettingUp('c1', normal)(3, refusal(500))).toBe(false);
    expect(retryWhileSettingUp('c1', normal)(0, refusal(500))).toBe(true);
    // A refusal of a collection this client did not create is real.
    expect(retryWhileSettingUp('someone-elses', () => false)(0, refusal(403))).toBe(false);
  });

  it('waits a little longer each time, up to a cap', () => {
    expect([0, 1, 2, 5].map(settingUpDelay)).toEqual([500, 1000, 1500, 1500]);
  });
});
