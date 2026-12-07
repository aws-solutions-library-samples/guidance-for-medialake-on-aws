/**
 * roleArn display-helper tests.
 *
 * The full ARN is constant boilerplate except for the trailing name, so the UI shows
 * the name and keeps the ARN as secondary detail. These pin the parsing — including
 * the cases where the helper must NOT hide a value it failed to parse.
 */

import { describe, it, expect } from 'vitest';
import { parseRoleArn, roleDisplayName } from '../roleArn';

describe('parseRoleArn', () => {
  it('extracts the role name and account from a standard role ARN', () => {
    const p = parseRoleArn('arn:aws:iam::123456789012:role/x2-dev-connector-a3ae69ce-role');
    expect(p.parsed).toBe(true);
    expect(p.name).toBe('x2-dev-connector-a3ae69ce-role');
    expect(p.accountId).toBe('123456789012');
    expect(p.full).toBe('arn:aws:iam::123456789012:role/x2-dev-connector-a3ae69ce-role');
  });

  it('returns the LAST segment when the role carries a path', () => {
    const p = parseRoleArn('arn:aws:iam::123456789012:role/service-role/nested/MyRole');
    expect(p.name).toBe('MyRole');
    expect(p.pathAndName).toBe('service-role/nested/MyRole');
  });

  it('handles non-aws partitions', () => {
    expect(parseRoleArn('arn:aws-us-gov:iam::123456789012:role/GovRole').name).toBe('GovRole');
  });

  it('passes a non-ARN string through verbatim rather than hiding it', () => {
    const p = parseRoleArn('not-an-arn');
    expect(p.parsed).toBe(false);
    expect(p.name).toBe('not-an-arn');
    expect(p.full).toBe('not-an-arn');
  });

  it('does not mangle a same-shaped ARN of another service', () => {
    const p = parseRoleArn('arn:aws:sqs:us-east-1:123456789012:x2-dev-queue');
    expect(p.parsed).toBe(false);
    expect(p.name).toBe('arn:aws:sqs:us-east-1:123456789012:x2-dev-queue');
  });
});

describe('roleDisplayName', () => {
  it('returns undefined for absent values so callers can render their own placeholder', () => {
    expect(roleDisplayName(undefined)).toBeUndefined();
    expect(roleDisplayName(null)).toBeUndefined();
    expect(roleDisplayName('')).toBeUndefined();
  });

  it('returns the friendly name for a role ARN', () => {
    expect(roleDisplayName('arn:aws:iam::123456789012:role/x2-dev-connector-b1512b51-role')).toBe(
      'x2-dev-connector-b1512b51-role'
    );
  });
});
