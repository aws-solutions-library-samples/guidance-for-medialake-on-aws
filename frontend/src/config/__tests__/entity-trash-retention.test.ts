/**
 * Deployment-configurable entity Trash retention.
 *
 * Deploy config `entities.trash.retention_days` → `ui.entityTrashRetentionDays` in
 * aws-exports.json → the delete confirmation's "for N days". A bad value falls through.
 */
import { describe, expect, it } from 'vitest';
import {
  DEFAULT_ENTITY_TRASH_RETENTION_DAYS,
  getEntityTrashRetentionDays,
  normalizeAwsConfig,
  parseEntityTrashRetentionDays,
} from '../awsConfig';

describe('parseEntityTrashRetentionDays', () => {
  it('accepts whole days in 1-3650, including numeric strings', () => {
    expect(parseEntityTrashRetentionDays(7)).toBe(7);
    expect(parseEntityTrashRetentionDays(' 90 ')).toBe(90);
  });

  it('rejects anything else', () => {
    for (const bad of [0, 3651, 1.5, '', 'x', null, undefined, {}]) {
      expect(parseEntityTrashRetentionDays(bad)).toBeNull();
    }
  });
});

describe('runtime config', () => {
  it('keeps a valid value and drops an invalid one', () => {
    const base = {
      region: 'us-east-1',
      Auth: { Cognito: { userPoolId: 'p', userPoolClientId: 'c', identityPoolId: 'i' } },
    };
    expect(
      normalizeAwsConfig({ ...base, ui: { entityTrashRetentionDays: 14 } }, 'test').ui
    ).toEqual({
      entityTrashRetentionDays: 14,
    });
    expect(
      normalizeAwsConfig({ ...base, ui: { entityTrashRetentionDays: -1 } }, 'test').ui
    ).toBeUndefined();
  });

  it('defaults to 30 with nothing loaded', () => {
    expect(getEntityTrashRetentionDays()).toBe(DEFAULT_ENTITY_TRASH_RETENTION_DAYS);
  });
});
