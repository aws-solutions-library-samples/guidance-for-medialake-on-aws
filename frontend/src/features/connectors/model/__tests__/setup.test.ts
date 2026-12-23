import { describe, expect, it } from 'vitest';
import {
  blocksLifecycleActions,
  countTotals,
  failedChecks,
  isAwaitingSetup,
  isUsableCount,
  latestSyncOfMode,
  setupRefusalKey,
  setupSecretRefusalKey,
  setupTemplate,
  setupUnavailableDetail,
  setupValueRows,
  showsCountPanel,
  attachmentFilename,
  isJsonDocument,
  parseSetupSecretAnswer,
  SETUP_TEMPLATE_FALLBACK_FILENAME,
} from '../setup';
import type { Connector, SyncHistoryEntry } from '../../types';

const entry = (over: Partial<SyncHistoryEntry> = {}): SyncHistoryEntry => ({
  syncId: 's1',
  type: 'manual',
  status: 'completed',
  startedAt: '2026-12-19T10:00:00Z',
  stats: {},
  triggeredBy: 'u',
  mode: 'count',
  ...over,
});

const landing = { name: 'ml-landing-1', region: 'us-east-1' };

describe('status helpers', () => {
  it('awaiting_setup is awaiting and blocks pause, resume and sync', () => {
    expect(isAwaitingSetup({ status: 'awaiting_setup' })).toBe(true);
    expect(blocksLifecycleActions({ status: 'awaiting_setup' })).toBe(true);
  });

  it('provisioning blocks the actions but is not awaiting setup', () => {
    expect(isAwaitingSetup({ status: 'provisioning' })).toBe(false);
    expect(blocksLifecycleActions({ status: 'provisioning' })).toBe(true);
  });

  it.each(['active', 'inactive', 'error', 'syncing'] as const)('%s does not block', (status) => {
    expect(blocksLifecycleActions({ status })).toBe(false);
    expect(isAwaitingSetup({ status })).toBe(false);
  });

  it('handles a missing connector', () => {
    expect(isAwaitingSetup(undefined)).toBe(false);
    expect(blocksLifecycleActions(null)).toBe(false);
  });
});

describe('setupRefusalKey', () => {
  it.each([
    ['SETUP_UNAVAILABLE', 'CONNECTORS.SETUP.ERRORS.UNAVAILABLE'],
    ['SETUP_NOT_SUPPORTED', 'CONNECTORS.SETUP.ERRORS.NOT_SUPPORTED'],
    ['CONNECTOR_PROVISIONING', 'CONNECTORS.SETUP.ERRORS.PROVISIONING'],
    ['CONNECTOR_AWAITING_SETUP', 'CONNECTORS.SETUP.ERRORS.AWAITING_SETUP'],
    ['SETUP_CHECK_WORKER_ERROR', 'CONNECTORS.SETUP.ERRORS.WORKER'],
    ['SETUP_CHECK_ANSWER_INVALID', 'CONNECTORS.SETUP.ERRORS.WORKER'],
  ])('maps %s', (code, key) => {
    expect(setupRefusalKey({ code, status: 409 }, 'FALLBACK')).toBe(key);
  });

  it('maps any other 502 to the worker wording', () => {
    expect(setupRefusalKey({ code: 'BAD_GATEWAY', status: 502 }, 'FALLBACK')).toBe(
      'CONNECTORS.SETUP.ERRORS.WORKER'
    );
  });

  it('falls back for anything else', () => {
    expect(setupRefusalKey({ code: 'NOPE', status: 500 }, 'FALLBACK')).toBe('FALLBACK');
    expect(setupRefusalKey(new Error('x'), 'FALLBACK')).toBe('FALLBACK');
    expect(setupRefusalKey(undefined, 'FALLBACK')).toBe('FALLBACK');
  });
});

describe('setup view helpers', () => {
  it('a git template needs repo, path and ref', () => {
    expect(
      setupTemplate({ kind: 'git', template: { repo: 'org/repo', path: 'a/b', ref: 'v1' } })
    ).toEqual({ kind: 'git', repo: 'org/repo', path: 'a/b', ref: 'v1' });
    expect(setupTemplate({ kind: 'git', template: { repo: 'org/repo' } })).toEqual({
      kind: 'none',
    });
  });

  it('a file template offers a download only when the view says one exists', () => {
    expect(setupTemplate({ kind: 'file', template: { download: true } })).toEqual({
      kind: 'download',
    });
    expect(setupTemplate({ kind: 'file', template: { download: false } })).toEqual({
      kind: 'none',
    });
    expect(setupTemplate({ kind: 'file', template: {} })).toEqual({ kind: 'none' });
  });

  it('gives the packed value alone when the view has one, else every value', () => {
    const values = [
      { name: 'a', value: '1' },
      { name: 'b', value: '2' },
    ];
    expect(setupValueRows({ values })).toEqual([
      { name: 'a', value: '1', packed: false },
      { name: 'b', value: '2', packed: false },
    ]);
    expect(setupValueRows({ values, pack: { name: 'p', value: 'eyJ9' } })).toEqual([
      { name: 'p', value: 'eyJ9', packed: true },
    ]);
  });

  it('lists failed checks only', () => {
    const rows = failedChecks([
      { name: 'a', status: 'pass' },
      { name: 'b', status: 'warn' },
      { name: 'c', status: 'fail' },
    ]);
    expect(rows.map((r) => r.name)).toEqual(['c']);
  });
});

describe('showsCountPanel', () => {
  const base: Pick<Connector, 'status' | 'landingBucket' | 'firstCopyStartedAt'> = {
    status: 'active',
    landingBucket: landing,
    firstCopyStartedAt: null,
  };

  it('shows for an active connector with a landing bucket and no first copy', () => {
    expect(showsCountPanel(base)).toBe(true);
  });

  it('is gone once the first copy has started', () => {
    expect(showsCountPanel({ ...base, firstCopyStartedAt: '2026-12-19T10:00:00Z' })).toBe(false);
  });

  it('is not shown without a landing bucket', () => {
    expect(showsCountPanel({ ...base, landingBucket: undefined })).toBe(false);
  });

  it.each(['awaiting_setup', 'provisioning', 'error', 'inactive'] as const)(
    'is not shown while %s',
    (status) => {
      expect(showsCountPanel({ ...base, status })).toBe(false);
    }
  );

  it('stays while a sync holds the lock', () => {
    expect(showsCountPanel({ ...base, status: 'syncing' })).toBe(true);
  });
});

describe('count totals', () => {
  it('picks the newest sync of the mode', () => {
    const older = entry({ syncId: 'old', startedAt: '2026-12-18T10:00:00Z' });
    const newer = entry({ syncId: 'new', startedAt: '2026-12-19T10:00:00Z' });
    const copy = entry({ syncId: 'copy', mode: 'copy', startedAt: '2026-12-19T11:00:00Z' });
    expect(latestSyncOfMode([older, copy, newer], 'count')?.syncId).toBe('new');
    expect(latestSyncOfMode([older], 'copy')).toBeUndefined();
    expect(latestSyncOfMode(undefined, 'count')).toBeUndefined();
  });

  it('reads objects and bytes, and null for what is not reported', () => {
    expect(
      countTotals(entry({ stats: { totalObjectsScanned: 12, totalBytesScanned: 2048 } }))
    ).toEqual({ objects: 12, bytes: 2048 });
    expect(countTotals(entry({ stats: {} }))).toEqual({ objects: null, bytes: null });
    expect(countTotals(undefined)).toEqual({ objects: null, bytes: null });
  });

  it('does not take the copy total or the worker report names for a scan total', () => {
    // objectsTotal is always on a history entry (0 for a count): it is not a scan total.
    expect(countTotals(entry({ stats: { objectsTotal: 7, objectsProcessed: 0 } }))).toEqual({
      objects: null,
      bytes: null,
    });
    // The wire is camelCase; the worker report's own names are not read.
    expect(
      countTotals(entry({ stats: { total_objects_scanned: 12, total_bytes_scanned: 2048 } }))
    ).toEqual({ objects: null, bytes: null });
    expect(isUsableCount(entry({ stats: { objectsTotal: 0 } }))).toBe(false);
  });

  it('zero is a real total', () => {
    expect(countTotals(entry({ stats: { totalObjectsScanned: 0 } })).objects).toBe(0);
  });

  it('a count is usable only when completed with an object total', () => {
    expect(isUsableCount(entry({ stats: { totalObjectsScanned: 3 } }))).toBe(true);
    expect(isUsableCount(entry({ status: 'running', stats: { totalObjectsScanned: 3 } }))).toBe(
      false
    );
    expect(isUsableCount(entry({ stats: {} }))).toBe(false);
    expect(isUsableCount(undefined)).toBe(false);
  });
});

describe('template download helpers', () => {
  it.each([
    ['attachment; filename="medialake-made-up-1a2b3c4d.json"', 'medialake-made-up-1a2b3c4d.json'],
    ['attachment; filename=plain.json', 'plain.json'],
    ['attachment; filename="a.json"; filename*=UTF-8\'\'b%20c.json', 'b c.json'],
    ['attachment; filename="../../etc/x.json"', 'x.json'],
    ['attachment; filename="C:\\\\temp\\\\y.json"', 'y.json'],
  ])('takes the file name from %s', (header, name) => {
    expect(attachmentFilename(header)).toBe(name);
  });

  it.each([
    null,
    undefined,
    '',
    'attachment',
    'attachment; filename=""',
    'attachment; filename=".."',
  ])('falls back to medialake-setup.json for %j', (header) => {
    expect(attachmentFilename(header)).toBe(SETUP_TEMPLATE_FALLBACK_FILENAME);
    expect(SETUP_TEMPLATE_FALLBACK_FILENAME).toBe('medialake-setup.json');
  });

  it('a malformed extended name falls back to the plain one', () => {
    expect(attachmentFilename('attachment; filename="ok.json"; filename*=UTF-8\'\'%E0%A4%A')).toBe(
      'ok.json'
    );
  });

  it('a JSON document is an object or an array', () => {
    expect(isJsonDocument('{"a":1}')).toBe(true);
    expect(isJsonDocument('[1]')).toBe(true);
    expect(isJsonDocument('"text"')).toBe(false);
    expect(isJsonDocument('null')).toBe(false);
    expect(isJsonDocument('<html>')).toBe(false);
  });

  it("gives the server's words only for SETUP_UNAVAILABLE", () => {
    expect(setupUnavailableDetail({ code: 'SETUP_UNAVAILABLE', message: ' no issuer ' })).toBe(
      'no issuer'
    );
    expect(setupUnavailableDetail({ code: 'SETUP_UNAVAILABLE', message: 'HTTP 409 error' })).toBe(
      undefined
    );
    expect(setupUnavailableDetail({ code: 'SETUP_UNAVAILABLE' })).toBeUndefined();
    expect(setupUnavailableDetail({ code: 'OTHER', message: 'x' })).toBeUndefined();
    expect(setupUnavailableDetail(null)).toBeUndefined();
  });
});

describe('setupSecretRefusalKey', () => {
  it.each([
    [{ code: 'SETUP_SECRET_BUSY', status: 409 }, 'CONNECTORS.SETUP.ERRORS.SECRET_BUSY'],
    [{ code: 'SETUP_CHECK_WORKER_ERROR', status: 502 }, 'CONNECTORS.SETUP.SECRET.WORKER'],
    [{ code: 'SETUP_CHECK_ANSWER_INVALID', status: 502 }, 'CONNECTORS.SETUP.SECRET.WORKER'],
    [{ code: 'BAD_GATEWAY', status: 502 }, 'CONNECTORS.SETUP.SECRET.WORKER'],
    [{ status: 502 }, 'CONNECTORS.SETUP.SECRET.WORKER'],
    [{ code: 'CONNECTOR_PROVISIONING', status: 409 }, 'CONNECTORS.SETUP.ERRORS.PROVISIONING'],
    [{ code: 'SETUP_NOT_SUPPORTED', status: 409 }, 'CONNECTORS.SETUP.ERRORS.NOT_SUPPORTED'],
    [{ code: 'NOT_FOUND', status: 404 }, 'CONNECTORS.SETUP.SECRET.FAILED'],
    [null, 'CONNECTORS.SETUP.SECRET.FAILED'],
  ])('%j reads as %s', (error, key) => {
    expect(setupSecretRefusalKey(error)).toBe(key);
  });

  it('the busy code also has its wording in the shared refusal keys', () => {
    expect(setupRefusalKey({ code: 'SETUP_SECRET_BUSY' }, 'X')).toBe(
      'CONNECTORS.SETUP.ERRORS.SECRET_BUSY'
    );
  });
});

describe('parseSetupSecretAnswer', () => {
  const value = 'v'.repeat(64);

  it('reads the contract answer', () => {
    expect(
      parseSetupSecretAnswer(
        { name: 'eventKey', value, previousValidUntil: '2026-12-20T06:12:00Z' },
        'eventKey'
      )
    ).toEqual({ name: 'eventKey', value, previousValidUntil: '2026-12-20T06:12:00Z' });
  });

  it('takes an answer with no time', () => {
    expect(parseSetupSecretAnswer({ name: 'eventKey', value }, 'eventKey')).toEqual({
      name: 'eventKey',
      value,
      previousValidUntil: null,
    });
  });

  it.each([
    ['another name', { name: 'other', value }],
    ['no value', { name: 'eventKey' }],
    ['an empty value', { name: 'eventKey', value: '' }],
    ['a number value', { name: 'eventKey', value: 7 }],
    ['a time that is not text', { name: 'eventKey', value, previousValidUntil: 1766211120 }],
    ['a time that does not parse', { name: 'eventKey', value, previousValidUntil: 'soon' }],
    ['an array', [value]],
    ['null', null],
    ['a text', value],
  ])('refuses %s', (_label, body) => {
    expect(parseSetupSecretAnswer(body, 'eventKey')).toBeNull();
  });
});
