/**
 * A connector's settings read through its type's declaration: what is sent on create,
 * the merge patch an edit sends, the rows every surface shows, and where a refusal's
 * problems land. Exercised on the real S3 4.0.0 declaration, and on small made-up
 * declarations for what S3's does not declare (a group of required children, a
 * setting that applies only under another's value) — nothing here knows a type.
 */

import { describe, expect, it } from 'vitest';
import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import { S3_ENTRY, s3Connector } from '../../__tests__/catalogFixtures';
import {
  applyMergePatch,
  connectorTypeLabel,
  displayParameters,
  hasCapability,
  identityParameters,
  problemsByField,
  refusalProblems,
  translatedProblems,
  settingRows,
  settingsForRequest,
  settingsPatch,
  createParameters,
  setupOutputNames,
  withOptionalParameters,
  withOptionalSchema,
  withoutSettings,
} from '../settings';

const t = (key: string, options?: Record<string, unknown>) =>
  typeof options?.defaultValue === 'string' ? options.defaultValue : key;

const descriptors = (list: Array<Record<string, unknown>>) =>
  list as unknown as NodeFieldDescriptor[];

const tagChildren = [
  { name: 'key', type: 'text', label: 'Tag', required: true, minLength: 1 },
  { name: 'value', type: 'text', label: 'Value', required: true, minLength: 1 },
];

/** A type bound to an integration, with optional groups whose children are required. */
const TAGGED = {
  parameters: descriptors([
    { name: 'integrationId', type: 'integration_reference', label: 'Store', required: true },
    { name: 'language', type: 'text', label: 'Language', required: false },
    {
      name: 'primaryTag',
      type: 'group',
      label: 'Primary tag',
      required: false,
      children: tagChildren,
    },
    {
      name: 'fallbackTag',
      type: 'group',
      label: 'Fallback tag',
      required: false,
      children: tagChildren,
    },
  ]),
  immutableParameters: ['integrationId'],
};

/** A setting (`batchSeconds`) that applies only while another (`batching`) is `fixed`. */
const BATCHED = descriptors([
  {
    name: 'batching',
    type: 'select',
    label: 'Batches',
    required: false,
    default: 'fixed',
    options: [
      { value: 'fixed', label: 'Fixed length' },
      { value: 'none', label: 'None' },
    ],
  },
  {
    name: 'batchSeconds',
    type: 'number',
    label: 'Batch length (seconds)',
    required: false,
    visibleWhen: { field: 'batching', equals: 'fixed' },
  },
  { name: 'pollSeconds', type: 'number', label: 'Poll interval (seconds)', required: false },
]);

describe('applyMergePatch (RFC 7386)', () => {
  it('merges objects, removes on null and replaces the rest', () => {
    expect(
      applyMergePatch(
        { a: 1, b: { c: 2, d: 3 }, list: ['x'], keep: true },
        { a: null, b: { c: null, e: 4 }, list: ['y'] }
      )
    ).toEqual({ b: { d: 3, e: 4 }, list: ['y'], keep: true });
  });

  it('replaces a non-object target and returns a non-object patch as is', () => {
    expect(applyMergePatch('text', { a: 1 })).toEqual({ a: 1 });
    expect(applyMergePatch({ a: 1 }, ['whole'])).toEqual(['whole']);
  });
});

describe('settingsForRequest', () => {
  it('leaves out emptied fields and blank optional groups', () => {
    expect(
      settingsForRequest(TAGGED.parameters, {
        integrationId: 'int-1',
        language: '',
        primaryTag: { key: '', value: '' },
        fallbackTag: { key: 'lang', value: 'en' },
      })
    ).toEqual({ integrationId: 'int-1', fallbackTag: { key: 'lang', value: 'en' } });
  });
});

describe('settingsPatch', () => {
  const stored = s3Connector().config;

  it('sends every mutable setting and never an immutable one', () => {
    expect(settingsPatch(S3_ENTRY, stored, { ...stored, bucketName: 'changed' })).toEqual({
      prefixFilter: { include: ['media/'], exclude: ['media/tmp/'] },
      dedupStrategy: 'link_and_review',
      maxConcurrency: 10,
    });
  });

  it('sends null for a setting that was set and is now cleared', () => {
    expect(
      settingsPatch(S3_ENTRY, stored, { ...stored, maxConcurrency: undefined, prefixFilter: {} })
    ).toEqual({
      prefixFilter: null,
      dedupStrategy: 'link_and_review',
      maxConcurrency: null,
    });
  });

  it('sends null for a cleared group child, which a merge would otherwise keep', () => {
    const taggedStored = { integrationId: 'int-1', fallbackTag: { key: 'lang', value: 'en' } };
    const patch = settingsPatch(TAGGED, taggedStored, {
      ...taggedStored,
      fallbackTag: { key: 'language', value: '' },
    });
    expect(patch.fallbackTag).toEqual({ key: 'language', value: null });
    // The identity is never sent.
    expect(patch).not.toHaveProperty('integrationId');
    // Applied as the server applies it, the child is gone rather than kept.
    expect((applyMergePatch(taggedStored, patch) as Record<string, unknown>).fallbackTag).toEqual({
      key: 'language',
    });
  });

  it('leaves out a setting that was never set and still is not', () => {
    expect(settingsPatch(S3_ENTRY, stored, { ...stored, fullSyncSchedule: '' })).not.toHaveProperty(
      'fullSyncSchedule'
    );
  });
});

describe('identity and display parameters', () => {
  it('reads the identity in the declaration order', () => {
    expect(identityParameters(S3_ENTRY).map((p) => p.name)).toEqual([
      'bucketName',
      'bucketRegion',
      'bucketAccountId',
      'prefix',
      'iamRoleArn',
      'uploadPermission',
    ]);
    expect(identityParameters(TAGGED).map((p) => p.name)).toEqual(['integrationId']);
    expect(identityParameters(undefined)).toEqual([]);
  });

  it('shows a version that declares nothing by its stored keys', () => {
    expect(displayParameters({ parameters: [] }, { legacyKey: 'v' })).toEqual([
      { name: 'legacyKey', type: 'text', label: 'legacyKey', required: false },
    ]);
    expect(displayParameters(S3_ENTRY, {})).toBe(S3_ENTRY.parameters);
  });

  it('offers what the version declares', () => {
    expect(hasCapability(s3Connector(), 'browse')).toBe(true);
    expect(hasCapability(s3Connector({ capabilities: ['poll'] }), 'browse')).toBe(false);
    expect(hasCapability(undefined, 'sync')).toBe(false);
  });
});

describe('settingRows', () => {
  it('labels by the declaration and reads option values as their labels', () => {
    const rows = settingRows(S3_ENTRY.parameters, s3Connector().config, {
      t,
      skipEmpty: 'optional',
    });
    expect(rows.map((row) => [row.path, row.label, row.value])).toEqual([
      ['bucketName', 'Bucket', { kind: 'text', text: 'prod-media-bucket' }],
      ['bucketRegion', 'Region', { kind: 'text', text: 'us-east-1' }],
      ['uploadPermission', 'Uploads', { kind: 'text', text: 'Read and write' }],
      [
        'prefixFilter',
        'Key filter',
        {
          kind: 'group',
          rows: [
            expect.objectContaining({
              path: 'prefixFilter.include',
              value: { kind: 'list', items: ['media/'] },
            }),
            expect.objectContaining({
              path: 'prefixFilter.exclude',
              value: { kind: 'list', items: ['media/tmp/'] },
            }),
          ],
        },
      ],
      ['dedupStrategy', 'Duplicate handling', { kind: 'text', text: 'Link and send for review' }],
      ['maxConcurrency', 'Maximum concurrency', { kind: 'text', text: '10' }],
    ]);
  });

  it('lists every setting, empty ones as such, when nothing is skipped', () => {
    const rows = settingRows(S3_ENTRY.parameters, {}, { t });
    expect(rows).toHaveLength(S3_ENTRY.parameters.length);
    expect(rows.every((row) => row.value.kind === 'empty')).toBe(true);
  });

  it('keeps a required empty setting in a review, and drops it from a compact identity', () => {
    expect(
      settingRows(TAGGED.parameters, {}, { t, skipEmpty: 'optional' }).map((row) => row.path)
    ).toEqual(['integrationId']);
    expect(settingRows(TAGGED.parameters, {}, { t, skipEmpty: 'all' })).toEqual([]);
  });

  it('has no row for a setting that does not apply, as the form has no field for it', () => {
    const paths = (batching: string) =>
      settingRows(BATCHED, { batching, batchSeconds: 60, pollSeconds: 10 }, { t }).map(
        (row) => row.path
      );
    expect(paths('fixed')).toContain('batchSeconds');
    // Stored with a value, but there are no batches to be that long.
    expect(paths('none')).not.toContain('batchSeconds');
    expect(paths('none')).toContain('pollSeconds');
  });

  it('reads booleans in words', () => {
    const rows = settingRows(
      [{ name: 'on', type: 'boolean', label: 'On', required: false }],
      { on: false },
      { t }
    );
    expect(rows[0]!.value).toEqual({ kind: 'text', text: 'common:LABELS.NO' });
  });
});

describe('refusals', () => {
  it('reads the {field, message} problems a refusal carries', () => {
    expect(
      refusalProblems({
        details: [
          { field: 'prefixFilter.include.0', message: 'bad pattern' },
          { message: 'whole settings' },
          { field: 'x' },
          'noise',
        ],
      })
    ).toEqual([
      { field: 'prefixFilter.include.0', message: 'bad pattern' },
      { field: '', message: 'whole settings' },
    ]);
    expect(
      refusalProblems({
        details: [{ field: 'writeIntegrationId', reason: 'MISSING', message: 'required' }],
      })
    ).toEqual([{ field: 'writeIntegrationId', reason: 'MISSING', message: 'required' }]);
    expect(refusalProblems(new Error('boom'))).toEqual([]);
    expect(refusalProblems({ details: { field: 'not a list' } })).toEqual([]);
  });

  it('puts each problem on the deepest field its path falls under', () => {
    expect(
      problemsByField(S3_ENTRY.parameters, [
        { field: 'prefixFilter.include.0', message: 'bad pattern' },
        { field: 'prefixFilter.include.3', message: 'another' },
        { field: 'config.bucketName', message: 'overlaps "Archive"' },
        { field: 'bogus', message: 'unknown setting' },
        { field: '', message: 'too large' },
      ])
    ).toEqual({
      byField: {
        'prefixFilter.include': 'bad pattern another',
        bucketName: 'overlaps "Archive"',
      },
      unplaced: [
        { field: 'bogus', message: 'unknown setting' },
        { field: '', message: 'too large' },
      ],
    });
  });
});

describe('connectorTypeLabel', () => {
  it("shows the catalog's display name, else the package name, then the type", () => {
    expect(connectorTypeLabel('ftp', { name: 'ftp-connector', displayName: 'FTP server' })).toBe(
      'FTP server'
    );
    expect(connectorTypeLabel('ftp', { name: 'ftp-connector', displayName: '' })).toBe(
      'ftp-connector'
    );
    expect(connectorTypeLabel('ftp')).toBe('ftp');
  });
});

describe('translatedProblems', () => {
  const known: Record<string, string> = {
    'settings:CONNECTORS.INTEGRATION_CHECK.MISSING': 'Choose one',
  };
  const lookup = (key: string, options?: Record<string, unknown>) =>
    known[key] ?? (typeof options?.defaultValue === 'string' ? options.defaultValue : key);

  it("reads a known reason in the user's words and keeps the rest", () => {
    expect(
      translatedProblems(
        [
          { field: 'w', reason: 'MISSING', message: 'server words' },
          { field: 'w', reason: 'SOMETHING_NEW', message: 'server words' },
          { field: 'x', message: 'no reason' },
        ],
        lookup
      )
    ).toEqual([
      { field: 'w', reason: 'MISSING', message: 'Choose one' },
      { field: 'w', reason: 'SOMETHING_NEW', message: 'server words' },
      { field: 'x', message: 'no reason' },
    ]);
  });
});

describe('settings typed back after the setup (setup.outputs)', () => {
  const parameters = descriptors([
    { name: 'account', type: 'text', label: 'Account', required: true },
    { name: 'returned', type: 'text', label: 'Returned', required: true },
  ]);
  const withOutputs = {
    parameters,
    setup: {
      kind: 'file' as const,
      path: 'customer/',
      values: [],
      secrets: [],
      outputs: ['returned'],
    },
  };

  it('names the outputs of a type with setup, and none without', () => {
    expect(setupOutputNames(withOutputs)).toEqual(['returned']);
    expect(setupOutputNames({ setup: null })).toEqual([]);
    expect(setupOutputNames(undefined)).toEqual([]);
  });

  it('leaves the outputs out of what create asks for, and keeps every setting without setup', () => {
    expect(createParameters(withOutputs).map((p) => p.name)).toEqual(['account']);
    expect(createParameters({ parameters, setup: null }).map((p) => p.name)).toEqual([
      'account',
      'returned',
    ]);
  });

  it('makes only the named settings optional', () => {
    const out = withOptionalParameters(parameters, ['returned']);
    expect(out.map((p) => [p.name, p.required])).toEqual([
      ['account', true],
      ['returned', false],
    ]);
    expect(withOptionalParameters(parameters, [])).toEqual(parameters);
  });

  it('drops only the named settings from the schema required list', () => {
    const schema = { type: 'object', required: ['account', 'returned'] };
    expect(withOptionalSchema(schema, ['returned'])).toEqual({
      type: 'object',
      required: ['account'],
    });
    expect(withOptionalSchema(schema, [])).toBe(schema);
    expect(withOptionalSchema(null, ['returned'])).toBeNull();
  });

  it('removes the named settings from a config and keeps the rest', () => {
    expect(withoutSettings({ account: 'a', returned: 'r' }, ['returned'])).toEqual({
      account: 'a',
    });
    expect(withoutSettings({ account: 'a' }, [])).toEqual({ account: 'a' });
  });
});
