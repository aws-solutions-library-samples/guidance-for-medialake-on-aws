/**
 * executionErrorModel — unit tests for SFN failure-cause parsing.
 *
 * The cases that matter are the shapes actually seen on the wire: a Python
 * Lambda error payload, a Node.js one, a `States.TaskFailed` wrapping another
 * encoded cause, and plain prose from a `Fail` state or the completion router.
 */

import { describe, it, expect } from 'vitest';
import { normalizeErrorPayload, parseExecutionError } from '../executionErrorModel';

/** The real blob that motivated this: one line, escaped stack, no structure. */
const PYTHON_CAUSE = JSON.stringify({
  errorMessage: "normalize-partition: no list at sourcePath='analysis' listPath='segments'",
  errorType: 'NodePermanentError',
  requestId: '7f7834c6-dacb-488f-a6b4-1a2b5e8de288',
  stackTrace: [
    '  File "/opt/python/node_middleware/decorator.py", line 1558, in wrapper\n    _raise_contract_error(error_class, cause or "Node execution failed", original_exc)\n',
    '  File "/opt/python/node_middleware/decorator.py", line 883, in _raise_contract_error\n    raise contract_exc from original\n',
  ],
});

describe('parseExecutionError — Python Lambda payload', () => {
  it('lifts the sentence out of the blob', () => {
    expect(parseExecutionError(PYTHON_CAUSE).message).toBe(
      "normalize-partition: no list at sourcePath='analysis' listPath='segments'"
    );
  });

  it('extracts the error type and request id as separate fields', () => {
    const parsed = parseExecutionError(PYTHON_CAUSE);
    expect(parsed.errorType).toBe('NodePermanentError');
    expect(parsed.requestId).toBe('7f7834c6-dacb-488f-a6b4-1a2b5e8de288');
  });

  it('splits each stackTrace entry into its own source lines', () => {
    // Two entries, each holding a File header + the offending source line: the
    // array length is NOT the line count, which is why it is normalized.
    const frames = parseExecutionError(PYTHON_CAUSE).stackFrames;
    expect(frames).toHaveLength(4);
    expect(frames[0]).toContain('line 1558, in wrapper');
    expect(frames[1]).toContain('_raise_contract_error(error_class');
    expect(frames.every((f) => !f.includes('\n'))).toBe(true);
  });

  it('pretty-prints the payload with no escaped newlines left in it', () => {
    const payload = parseExecutionError(PYTHON_CAUSE).payload;
    expect(payload).toBeDefined();
    expect(payload).toContain('\n  "errorType": "NodePermanentError"');
    // The blob's defining flaw: `\n` rendered as two literal characters.
    expect(payload).not.toContain('\\n');
  });

  it('keeps the original string verbatim', () => {
    expect(parseExecutionError(PYTHON_CAUSE).raw).toBe(PYTHON_CAUSE);
  });
});

describe('parseExecutionError — other wire shapes', () => {
  it('reads a Node.js payload trace', () => {
    const parsed = parseExecutionError(
      JSON.stringify({
        errorType: 'TypeError',
        errorMessage: 'x is not a function',
        trace: ['TypeError: x is not a function', '    at handler (/var/task/index.js:12:3)'],
      })
    );
    expect(parsed.message).toBe('x is not a function');
    expect(parsed.stackFrames).toEqual([
      'TypeError: x is not a function',
      '    at handler (/var/task/index.js:12:3)',
    ]);
  });

  it('prefers the innermost cause over the transport wrapper', () => {
    // `States.TaskFailed` names the mechanism; the nested payload names the
    // failure. The nested one is what an operator needs.
    const parsed = parseExecutionError(
      JSON.stringify({
        errorType: 'States.TaskFailed',
        cause: JSON.stringify({
          errorType: 'NodeContractError',
          errorMessage: 'missing required input',
          requestId: 'req-9',
        }),
      })
    );
    expect(parsed.errorType).toBe('NodeContractError');
    expect(parsed.message).toBe('missing required input');
    expect(parsed.requestId).toBe('req-9');
  });

  it('decodes a nested cause into real structure in the formatted payload', () => {
    const payload = parseExecutionError(
      JSON.stringify({ errorType: 'States.TaskFailed', cause: JSON.stringify({ code: 42 }) })
    ).payload;
    expect(payload).toContain('"code": 42');
    expect(payload).not.toContain('\\"code\\"');
  });

  it('falls back to an undecodable nested cause as the headline', () => {
    const parsed = parseExecutionError(
      JSON.stringify({ Error: 'States.Timeout', Cause: 'the state timed out' })
    );
    expect(parsed.message).toBe('the state timed out');
    expect(parsed.errorType).toBe('States.Timeout');
  });

  it('passes plain prose through untouched, with nothing to expand', () => {
    const raw = 'Child failed: NodePermanentError [child_execution_id=child-def456]';
    const parsed = parseExecutionError(raw);
    expect(parsed.message).toBe(raw);
    expect(parsed.payload).toBeUndefined();
    expect(parsed.stackFrames).toEqual([]);
  });

  it('treats a malformed JSON-looking cause as prose rather than losing it', () => {
    const raw = '{not really json';
    const parsed = parseExecutionError(raw);
    expect(parsed.message).toBe(raw);
    expect(parsed.payload).toBeUndefined();
  });

  it('does not decode a bare scalar that JSON.parse would accept', () => {
    // Without the container check, `JSON.parse('42')` succeeds and a cause of
    // "42" would come back as a number instead of the text that was stored.
    expect(parseExecutionError('42').message).toBe('42');
    expect(parseExecutionError('null').message).toBe('null');
  });

  it('reports no message for an empty cause', () => {
    expect(parseExecutionError('   ').message).toBeUndefined();
  });

  it('masks secret-looking keys in the formatted payload', () => {
    const payload = parseExecutionError(
      JSON.stringify({ errorMessage: 'boom', context: { api_key: 'AKIA-live' } })
    ).payload;
    expect(payload).toContain('"api_key": "***"');
    expect(payload).not.toContain('AKIA-live');
  });

  it('masks secrets that were hidden inside an encoded nested cause', () => {
    // Normalization has to run before masking, or the secret is still a
    // substring of an opaque string when the mask walks the tree.
    const payload = parseExecutionError(
      JSON.stringify({ cause: JSON.stringify({ password: 'hunter2' }) })
    ).payload;
    expect(payload).not.toContain('hunter2');
  });

  it('terminates on a self-similar payload instead of recursing forever', () => {
    // Nesting is capped at 12 because each re-encoding roughly doubles the
    // string's length; 12 is already well past the MAX_DEPTH ceiling.
    let nested = JSON.stringify({ errorMessage: 'deepest' });
    for (let i = 0; i < 12; i += 1) nested = JSON.stringify({ cause: nested });
    expect(() => parseExecutionError(nested)).not.toThrow();
  });
});

describe('normalizeErrorPayload', () => {
  it('splits a multi-line string into lines', () => {
    expect(normalizeErrorPayload('a\nb\n')).toEqual(['a', 'b']);
  });

  it('leaves a single line as a string, trailing newline and all', () => {
    // A one-element array would read as "a list of one thing" where there is
    // only ever one thing.
    expect(normalizeErrorPayload('only one\n')).toBe('only one\n');
  });

  it('leaves non-string scalars alone', () => {
    expect(normalizeErrorPayload({ n: 1, b: true, z: null })).toEqual({ n: 1, b: true, z: null });
  });
});

describe('parseExecutionError — outcome table', () => {
  const row = (ref: string, over: Record<string, unknown> = {}) => ({
    ref,
    operation: 'createEntity',
    entity: 'ent-1',
    status: 'rejected',
    code: 'VALIDATION_FAILED',
    cause: 'name is required',
    ...over,
  });

  it('reads a table at the top of the payload', () => {
    const raw = JSON.stringify({ errorMessage: '1 of 2 rejected', table: [row('a'), row('b')] });
    expect(parseExecutionError(raw).outcomeTable).toEqual([row('a'), row('b')]);
  });

  it('reads a table from the error context, also when the context is a JSON string', () => {
    const inContext = JSON.stringify({ errorMessage: 'x', context: { table: [row('a')] } });
    expect(parseExecutionError(inContext).outcomeTable).toEqual([row('a')]);
    const encoded = JSON.stringify({
      errorMessage: 'x',
      errorContext: JSON.stringify({ table: [row('z')] }),
    });
    expect(parseExecutionError(encoded).outcomeTable).toEqual([row('z')]);
  });

  it('prefers the innermost cause, which is where the node reported it', () => {
    const inner = JSON.stringify({ errorMessage: 'inner', table: [row('inner')] });
    const outer = JSON.stringify({
      errorType: 'States.TaskFailed',
      cause: inner,
      table: [row('outer')],
    });
    expect(parseExecutionError(outer).outcomeTable?.map((r) => r.ref)).toEqual(['inner']);
  });

  it('drops non-object rows and blanks missing or non-text cells', () => {
    const raw = JSON.stringify({ table: [null, 'x', { ref: 'a', code: 7, cause: { no: 1 } }] });
    expect(parseExecutionError(raw).outcomeTable).toEqual([
      { ref: 'a', operation: '', entity: '', status: '', code: '7', cause: '' },
    ]);
  });

  it('has no table for prose, no table key, an empty list or a non-list', () => {
    expect(parseExecutionError('Child failed').outcomeTable).toBeUndefined();
    expect(parseExecutionError(JSON.stringify({ errorMessage: 'x' })).outcomeTable).toBeUndefined();
    expect(parseExecutionError(JSON.stringify({ table: [] })).outcomeTable).toBeUndefined();
    expect(parseExecutionError(JSON.stringify({ table: 'rows' })).outcomeTable).toBeUndefined();
    expect(parseExecutionError(JSON.stringify({ table: [1, 2] })).outcomeTable).toBeUndefined();
  });
});
