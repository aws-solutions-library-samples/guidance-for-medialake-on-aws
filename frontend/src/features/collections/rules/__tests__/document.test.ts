import { describe, expect, it } from 'vitest';
import type { RuleClause, RuleDocument } from '../../types';
import {
  appendClause,
  countLeaves,
  depthOf,
  documentProblem,
  emptyDocument,
  flattenLeaves,
  getNode,
  groupViolations,
  leafProblem,
  nodeKey,
  parseBound,
  parseInValues,
  parseViolationPath,
  pruneEmptyGroups,
  removeNode,
  replaceNode,
  selectionFromDocument,
  toggleNot,
  violationsFromError,
} from '../document';

const video: RuleClause = { field: 'media_type', op: 'in', value: ['video'] };
const draft: RuleClause = { field: 'tags', op: 'in', value: ['draft'] };
const root = (...clauses: RuleClause[]): RuleClause => ({ op: 'and', clauses });

describe('tree edits', () => {
  it('replaces, appends and removes nodes without mutating the original', () => {
    const original = root(video, draft);
    const frozen = JSON.stringify(original);

    const replaced = replaceNode(original, [1], { field: 'tags', op: 'exists' });
    expect(getNode(replaced, [1])).toEqual({ field: 'tags', op: 'exists' });

    const appended = appendClause(original, [], { field: 'size', op: 'exists' });
    expect(countLeaves(appended)).toBe(3);

    const removed = removeNode(original, [0]);
    expect(flattenLeaves(removed).map((l) => l.leaf.field)).toEqual(['tags']);
    expect(JSON.stringify(original)).toBe(frozen);
  });

  it('wraps a node in not and unwraps it again', () => {
    const wrapped = toggleNot(root(video), [0]);
    expect(getNode(wrapped, [0])).toEqual({ op: 'not', clause: video });
    expect(flattenLeaves(wrapped)[0]).toMatchObject({ negated: true, path: [0, 0] });
    expect(toggleNot(wrapped, [0])).toEqual(root(video));
  });

  it('removing the only clause of a not removes the not', () => {
    const wrapped = root({ op: 'not', clause: video }, draft);
    expect(removeNode(wrapped, [0, 0])).toEqual(root(draft));
  });

  it('never removes the root', () => {
    expect(removeNode(root(video), [])).toEqual(root(video));
  });

  it('counts depth the way Search does: every node on a path, root included', () => {
    expect(depthOf(video)).toBe(1);
    expect(depthOf(root({ op: 'not', clause: video }))).toBe(3);
  });

  it('drops empty groups but keeps an empty root', () => {
    expect(pruneEmptyGroups(root(video, { op: 'or', clauses: [] }))).toEqual(root(video));
    expect(pruneEmptyGroups(root({ op: 'not', clause: { op: 'or', clauses: [] } }))).toEqual(
      root()
    );
    expect(pruneEmptyGroups(root())).toEqual(root());
  });
});

describe('what stops a document', () => {
  const doc = (match: RuleClause): RuleDocument => ({ ...emptyDocument('asset'), match });

  it('reports empty, incomplete, too many and too deep documents', () => {
    expect(documentProblem(doc(root()))).toBe('EMPTY');
    expect(documentProblem(doc(root({ field: 'tags', op: 'in', value: [] })))).toBe('INCOMPLETE');
    expect(documentProblem(doc(root({ field: 'size', op: 'range' })))).toBe('INCOMPLETE');
    expect(documentProblem(doc(root(video, draft)), { maxDepth: 5, maxLeafClauses: 1 })).toBe(
      'TOO_MANY_CLAUSES'
    );
    expect(
      documentProblem(doc(root({ op: 'not', clause: video })), { maxDepth: 2, maxLeafClauses: 9 })
    ).toBe('TOO_DEEP');
    expect(documentProblem(doc(root(video)))).toBeNull();
  });

  it('flags a leaf without values or bounds', () => {
    expect(leafProblem({ field: 'a', op: 'in', value: [] })).toBe('NO_VALUES');
    expect(leafProblem({ field: 'a', op: 'range', gte: 1 })).toBeNull();
    expect(leafProblem({ field: 'a', op: 'exists' })).toBeNull();
  });
});

describe('value parsing', () => {
  it('parses comma text by field type', () => {
    expect(parseInValues('a, b,, c', 'keyword')).toEqual(['a', 'b', 'c']);
    expect(parseInValues('1, 2, x, 3.5', 'integer')).toEqual([1, 2]);
    expect(parseInValues('true, nope, false', 'boolean')).toEqual([true, false]);
  });

  it('parses range bounds as numbers for numeric fields and text for dates', () => {
    expect(parseBound(' 12 ', 'integer')).toBe(12);
    expect(parseBound('x', 'float')).toBeUndefined();
    expect(parseBound('2026-01-01', 'date')).toBe('2026-01-01');
    expect(parseBound('  ', 'date')).toBeUndefined();
  });
});

describe("Search's per-path messages", () => {
  it('walks clauses and not to the node a path names', () => {
    expect(parseViolationPath('match')).toEqual({ node: [], rest: '' });
    expect(parseViolationPath('match.clauses[1].clause.clauses[0].value[2]')).toEqual({
      node: [1, 0, 0],
      rest: 'value[2]',
    });
    expect(parseViolationPath('match.clauses')).toEqual({ node: [], rest: 'clauses' });
    expect(parseViolationPath('rule.target')).toBeNull();
  });

  it('groups messages by node and keeps document-level ones general', () => {
    const grouped = groupViolations([
      { path: 'match.clauses[0].field', message: 'unknown field' },
      { path: 'match.clauses[0].value', message: 'must be a non-empty array' },
      { path: 'rule.target', message: 'bad target' },
    ]);
    expect(grouped.byNode.get(nodeKey([0]))).toEqual([
      'unknown field',
      'must be a non-empty array',
    ]);
    expect(grouped.general).toEqual(['bad target']);
  });

  it('reads violations from an API error in either shape', () => {
    expect(
      violationsFromError({ details: { violations: [{ field: 'match', message: 'm' }] } })
    ).toEqual([{ path: 'match', message: 'm' }]);
    expect(violationsFromError({ validationErrors: [{ field: 'x', message: 'y' }] })).toEqual([
      { path: 'x', message: 'y' },
    ]);
    expect(violationsFromError(new Error('boom'))).toEqual([]);
    expect(violationsFromError(null)).toEqual([]);
  });
});

describe('selectionFromDocument', () => {
  it('reads top-level in and range conditions as facet selections', () => {
    const selection = selectionFromDocument({
      ...emptyDocument('asset'),
      match: root(
        video,
        { field: 'size', op: 'range', gte: 5 },
        {
          op: 'not',
          clause: draft,
        }
      ),
    });
    expect(selection.facetValues).toEqual({ media_type: ['video'] });
    expect(selection.facetRanges).toEqual({ size: { min: '5', max: undefined } });
  });
});
