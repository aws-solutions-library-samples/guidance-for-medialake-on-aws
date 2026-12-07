/**
 * A failed save says why, names the node by what the user sees, and points at it.
 *
 * Before this the canvas could only ever say "Couldn't save the pipeline": the
 * server's reason was in the response in a shape the client did not read.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { ApiError } from '@/shared/api';
import { describeSaveFailure, problemLines, problemMessage } from '../utils/saveFailure';
import { clearIssuesOnChange, getSaveIssues, getSaveIssuesActions } from '../store/saveIssuesStore';

const validationError = () =>
  new ApiError({
    status: 400,
    error: {
      code: 'PIPE_VALIDATION_FAILED',
      message:
        "Required input 'upstream_result' on node 'presign_2' has no incoming connections. (and 1 more problem)",
      details: [
        {
          code: 'PIPE_009',
          message:
            "Required input 'upstream_result' on node 'presign_2' has no incoming connections.",
          instanceId: 'n_p2',
        },
        { code: 'PIPE_006', message: "Cyclic dependency detected involving nodes: ['a', 'b']" },
      ],
    },
  } as never);

describe('describeSaveFailure', () => {
  it('reads every problem and the node each is about', () => {
    const f = describeSaveFailure(validationError());
    expect(f.isValidation).toBe(true);
    expect(f.problems.map((p) => p.code)).toEqual(['PIPE_009', 'PIPE_006']);
    expect(f.nodeIds).toEqual(['n_p2']);
  });

  it('leads each line with the node LABEL the user sees, not the alias', () => {
    const lines = problemLines(describeSaveFailure(validationError()), (id) =>
      id === 'n_p2' ? 'Resolve Audio (2)' : undefined
    );
    expect(lines[0]).toBe(
      "Resolve Audio (2): Required input 'upstream_result' on node 'presign_2' has no incoming connections."
    );
    // A graph-wide problem has no node, so no prefix.
    expect(lines[1]).toBe("Cyclic dependency detected involving nodes: ['a', 'b']");
  });

  it('reads field, scope and params when they have the expected shape, and drops the rest', () => {
    const f = describeSaveFailure(
      new ApiError({
        status: 400,
        error: {
          code: 'PIPE_VALIDATION_FAILED',
          message: 'x',
          details: [
            {
              code: 'PIPE_035',
              message: "'embed': setting 'text' is required",
              instanceId: 'n_1',
              field: 'text',
              fieldScope: 'parameter',
              params: { alias: 'embed', field: 'text', rule: 'REQUIRED', bad: { x: 1 } },
            },
            { code: 'PIPE_035', message: 'm', field: 7, fieldScope: 'node' },
          ],
        },
      } as never)
    );
    expect(f.problems[0]).toMatchObject({
      field: 'text',
      fieldScope: 'parameter',
      params: { alias: 'embed', field: 'text', rule: 'REQUIRED' },
    });
    expect(f.problems[1]!.field).toBeUndefined();
    expect(f.problems[1]!.fieldScope).toBeUndefined();
  });

  it('words a problem through its code template, falling back to the English message', () => {
    const t = (key: string, o?: Record<string, unknown>) =>
      key === 'ERRORS.PIPE_035.REQUIRED' ? `requis: ${String(o?.field)}` : '';
    expect(
      problemMessage(
        { code: 'PIPE_035', message: 'english', params: { field: 'text', rule: 'REQUIRED' } },
        t
      )
    ).toBe('requis: text');
    expect(problemMessage({ code: 'PIPE_999', message: 'english', params: { a: 1 } }, t)).toBe(
      'english'
    );
    expect(problemMessage({ code: 'PIPE_035', message: 'english' }, t)).toBe('english');
  });

  it('falls back to the server message for other failures, never to "HTTP 500 error"', () => {
    const real = new ApiError({
      status: 409,
      error: { code: 'CONFLICT', message: 'Someone else saved first' },
    } as never);
    expect(describeSaveFailure(real)).toMatchObject({
      isValidation: false,
      fallbackMessage: 'Someone else saved first',
    });
    const bare = new ApiError({
      status: 500,
      error: { code: 'INTERNAL_ERROR', message: 'HTTP 500 error' },
    } as never);
    expect(describeSaveFailure(bare).fallbackMessage).toBeUndefined();
    expect(describeSaveFailure(new Error('network')).isValidation).toBe(false);
  });
});

describe('a node stops showing a problem once it is fixed', () => {
  type S = {
    nodes: { id: string; data: unknown }[];
    edges: { id: string; source: string; target: string }[];
  };
  let listener: (s: S) => void;
  const subscribe = (l: (s: S) => void) => {
    listener = l;
    return () => {};
  };
  const dataA = { label: 'a' };
  const dataB = { label: 'b' };
  const base: S = {
    nodes: [
      { id: 'a', data: dataA },
      { id: 'b', data: dataB },
    ],
    edges: [],
  };

  beforeEach(() => {
    const issue = { code: 'PIPE_009', message: 'unconnected' };
    getSaveIssuesActions().report({ a: [issue], b: [issue] });
    clearIssuesOnChange(subscribe, base);
  });

  it('connecting a node clears it, and only it', () => {
    listener({ ...base, edges: [{ id: 'e', source: 'x', target: 'a' }] });
    expect(Object.keys(getSaveIssues())).toEqual(['b']);
  });

  it('editing a node clears it', () => {
    listener({
      ...base,
      nodes: [
        { id: 'a', data: dataA },
        { id: 'b', data: { label: 'b', x: 1 } },
      ],
    });
    expect(Object.keys(getSaveIssues())).toEqual(['a']);
  });

  it('dragging does not — moving a node does not fix it', () => {
    // Same data objects, same edges: what a position-only change looks like.
    listener({
      nodes: [
        { id: 'a', data: dataA },
        { id: 'b', data: dataB },
      ],
      edges: [],
    });
    expect(Object.keys(getSaveIssues()).sort()).toEqual(['a', 'b']);
  });
});
