/**
 * The save-issues store keeps each issue's field, and drops a field's issues once it is
 * edited.
 */

import { beforeEach, describe, expect, it } from 'vitest';
import { getSaveIssues, getSaveIssuesActions } from '../saveIssuesStore';

beforeEach(() => {
  getSaveIssuesActions().report({
    n_1: [
      { code: 'PIPE_035', message: 'text is required', field: 'text', fieldScope: 'parameter' },
      { code: 'PIPE_035', message: 'dim too big', field: 'dimension', fieldScope: 'parameter' },
      { code: 'PIPE_009', message: 'not connected' },
    ],
    n_2: [{ code: 'PIPE_035', message: 'x', field: 'text' }],
  });
});

describe('saveIssuesStore', () => {
  it('keeps the whole issue, field and scope included', () => {
    expect(getSaveIssues().n_1![0]).toEqual({
      code: 'PIPE_035',
      message: 'text is required',
      field: 'text',
      fieldScope: 'parameter',
    });
  });

  it('clearField drops only that node and field', () => {
    getSaveIssuesActions().clearField('n_1', 'text');
    expect(getSaveIssues().n_1!.map((i) => i.message)).toEqual(['dim too big', 'not connected']);
    expect(getSaveIssues().n_2).toHaveLength(1);
  });

  it('clearing a node’s last issue removes the node', () => {
    getSaveIssuesActions().clearField('n_2', 'text');
    expect(getSaveIssues()).not.toHaveProperty('n_2');
  });

  it('clearField on a field with no issue changes nothing', () => {
    const before = getSaveIssues();
    getSaveIssuesActions().clearField('n_1', 'nope');
    expect(getSaveIssues()).toBe(before);
  });
});
