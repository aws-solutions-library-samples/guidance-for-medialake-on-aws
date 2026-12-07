/**
 * The settings form's values read as the schema means them: a control's "nothing"
 * (`''`, a blank optional group) is the schema's "absent".
 */

import { describe, expect, it } from 'vitest';
import type { NodeFieldDescriptor } from '../api/nodeTypes';
import {
  applyFieldUpdates,
  compactFormValues,
  isEmptyFormValue,
  pruneEmptyOptionalGroups,
} from '../utils/formValues';

const fields = (list: Array<Record<string, unknown>>) => list as unknown as NodeFieldDescriptor[];

const FLOW_TAG = {
  type: 'group',
  required: false,
  children: [
    { name: 'key', type: 'text', label: 'Tag', required: true },
    { name: 'value', type: 'text', label: 'Value', required: true },
  ],
};

const PARAMETERS = fields([
  { name: 'region', type: 'text', label: 'Region' },
  { name: 'nullableNote', type: 'text', label: 'Note', nullable: true },
  { name: 'primaryVideoFlowTag', label: 'Video tag', ...FLOW_TAG },
  { name: 'required', label: 'Required group', ...FLOW_TAG, required: true },
  {
    name: 'prefixFilter',
    type: 'group',
    label: 'Key filter',
    children: [
      { name: 'include', type: 'array', items: 'text', label: 'Include' },
      { name: 'exclude', type: 'array', items: 'text', label: 'Exclude' },
      { name: 'nested', label: 'Nested', ...FLOW_TAG },
    ],
  },
]);

describe('isEmptyFormValue', () => {
  it('reads absent, null, empty text, empty lists and empty objects as nothing', () => {
    for (const empty of [undefined, null, '', [], {}, { key: '', value: '' }, { a: { b: [] } }]) {
      expect(isEmptyFormValue(empty)).toBe(true);
    }
  });

  it('reads zero, false and any text as a value', () => {
    for (const value of [0, false, ' ', 'x', ['a'], { key: 'role', value: '' }]) {
      expect(isEmptyFormValue(value)).toBe(false);
    }
  });
});

describe('pruneEmptyOptionalGroups', () => {
  it('leaves out an optional group that holds nothing, at every depth', () => {
    expect(
      pruneEmptyOptionalGroups(PARAMETERS, {
        region: '',
        primaryVideoFlowTag: { key: '', value: '' },
        required: { key: '', value: '' },
        prefixFilter: { include: ['a/'], exclude: [], nested: { key: '' } },
      })
    ).toEqual({
      // Not this function's business: it only drops whole blank optional groups.
      region: '',
      // Required: kept, so its required children are reported.
      required: { key: '', value: '' },
      prefixFilter: { include: ['a/'], exclude: [] },
    });
  });

  it('keeps a half-filled optional group, so it is refused rather than silently dropped', () => {
    const values = { primaryVideoFlowTag: { key: 'role', value: '' } };
    expect(pruneEmptyOptionalGroups(PARAMETERS, values)).toBe(values);
  });

  it('returns the same object when nothing is pruned', () => {
    const values = { region: 'eu-west-1' };
    expect(pruneEmptyOptionalGroups(PARAMETERS, values)).toBe(values);
  });
});

describe('compactFormValues', () => {
  it('drops empty text and null, keeps empty lists and nullable nulls', () => {
    expect(
      compactFormValues(PARAMETERS, {
        region: '',
        nullableNote: null,
        prefixFilter: { include: [], exclude: ['tmp/'], nested: { key: 'k', value: '' } },
        unknown: null,
      })
    ).toEqual({
      nullableNote: null,
      prefixFilter: { include: [], exclude: ['tmp/'], nested: { key: 'k' } },
    });
  });
});

describe('applyFieldUpdates', () => {
  const DEPENDENT = fields([
    { name: 'integrationId', type: 'integration_reference', label: 'Store' },
    { name: 'sourceId', type: 'select', label: 'Source', dependsOn: 'integrationId' },
    { name: 'tags', type: 'multiselect', label: 'Tags', dependsOn: 'integrationId' },
    { name: 'endpoint', type: 'text', label: 'Endpoint' },
  ]);
  const STORED = { integrationId: 'int-1', sourceId: 'src-1', tags: ['a'], endpoint: 'e' };

  it('clears what depends on a changed field: a select to unset, a multiselect to []', () => {
    expect(applyFieldUpdates(DEPENDENT, STORED, { integrationId: 'int-2' })).toEqual({
      integrationId: 'int-2',
      sourceId: undefined,
      tags: [],
      endpoint: 'e',
    });
  });

  it('clears nothing when the value did not change', () => {
    expect(applyFieldUpdates(DEPENDENT, STORED, { integrationId: 'int-1' })).toEqual(STORED);
  });

  it('keeps a dependent the same update sets', () => {
    expect(
      applyFieldUpdates(DEPENDENT, STORED, { integrationId: 'int-2', sourceId: 'src-9' })
    ).toMatchObject({ integrationId: 'int-2', sourceId: 'src-9', tags: [] });
  });
});
