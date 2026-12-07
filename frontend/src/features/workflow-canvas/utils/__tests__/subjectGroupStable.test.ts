/**
 * The subject group must compare equal across renders: the node panel keeps the
 * upstream list by value, so a group that differed on every call (a new `reference`
 * arrow each time) made the panel set state on every render, and React stopped it
 * with error #301 on every node that declares `consumes.subject`.
 */
import { describe, expect, it } from 'vitest';
import { sameValue } from '../../components/node-panel/panelDraft';
import { subjectGroup } from '../subjectReferences';

describe('subjectGroup', () => {
  it('is the same value on every call, with a new t each time', () => {
    const consumes = { subject: 'optional' as const, accepts: ['source/original'] };
    const a = subjectGroup(consumes, (k) => k);
    const b = subjectGroup(consumes, (k) => k);
    expect(sameValue(a, b)).toBe(true);
    expect(a!.reference!('url')).toBe('{{subject.url}}');
  });
});
