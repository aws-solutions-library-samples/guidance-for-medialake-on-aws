import { describe, expect, it } from 'vitest';
import {
  copyTargetCandidates,
  defaultCopyTarget,
  refusalMessageKey,
  newCopyFolder,
  suggestedCopyPrefix,
  withCopyTargetDefaults,
  withCopyTargetPicker,
} from '../copyTarget';
import { canSyncSources, syncEngine } from '../sync';
import { targetedBy } from '../targeted';
import { ApiError } from '@/shared/api';
import { TARGET_CONNECTORS, connectorRow } from '../../__tests__/copyingFixtures';
import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';

const DECLARATION = {
  connector: 'destinationConnectorId',
  prefix: 'destinationPrefix',
  targetTypes: ['s3'],
};

describe('copy targets', () => {
  it('offers live same-account connectors of the allowed types only', () => {
    expect(copyTargetCandidates(TARGET_CONNECTORS, DECLARATION).map((c) => c.connectorId)).toEqual([
      'conn-intake',
      'conn-archive',
    ]);
    expect(
      copyTargetCandidates([connectorRow({ satelliteId: 'sat-1' })], DECLARATION)
    ).toHaveLength(0);
  });

  it('offers the managed intake first', () => {
    expect(
      defaultCopyTarget(copyTargetCandidates(TARGET_CONNECTORS, DECLARATION))?.connectorId
    ).toBe('conn-intake');
    expect(defaultCopyTarget([connectorRow()])).toBeUndefined();
  });

  it("suggests a path in the tenant's shared area, or under the target's watched prefix", () => {
    const [intake, archive] = TARGET_CONNECTORS;
    expect(suggestedCopyPrefix(intake, 'tenant-1', 'box')).toBe('shared/tenant-1/box/');
    // No tenant known: no guess at a managed path the service would refuse.
    expect(suggestedCopyPrefix(intake, null, 'box')).toBe('');
    expect(suggestedCopyPrefix(archive, 'tenant-1', 'box')).toBe('media/box/');
    expect(suggestedCopyPrefix(connectorRow(), 'tenant-1', 'box')).toBe('box/');
    expect(suggestedCopyPrefix(undefined, 'tenant-1', 'box')).toBe('');
  });

  it('turns the target setting into a pick and leaves the rest as declared', () => {
    const fields = [
      { name: 'destinationConnectorId', type: 'text', label: 'To', required: true },
      { name: 'destinationPrefix', type: 'text', label: 'Path', required: true },
    ] as NodeFieldDescriptor[];
    const [picker, path] = withCopyTargetPicker(
      fields,
      DECLARATION,
      TARGET_CONNECTORS.slice(0, 2),
      (c) => c.name
    );
    expect(picker).toMatchObject({
      type: 'select',
      options: [
        { value: 'conn-intake', label: 'Intake' },
        { value: 'conn-archive', label: 'Archive' },
      ],
    });
    expect(path).toBe(fields[1]);
    expect(withCopyTargetPicker(fields, null, [], () => '')).toEqual(fields);
  });

  it('fills the default target and path without overriding values already set', () => {
    const intake = TARGET_CONNECTORS[0];
    expect(withCopyTargetDefaults({}, DECLARATION, intake, 'tenant-1', 'box')).toEqual({
      destinationConnectorId: 'conn-intake',
      destinationPrefix: 'shared/tenant-1/box/',
    });
    expect(
      withCopyTargetDefaults({ destinationPrefix: 'mine/' }, DECLARATION, intake, 't', 'box')
    ).toEqual({ destinationConnectorId: 'conn-intake', destinationPrefix: 'mine/' });
  });

  it('knows the create refusals by code', () => {
    for (const code of [
      'COPY_TARGET_REQUIRED',
      'COPY_TARGET_NOT_FOUND',
      'COPY_TARGET_TYPE',
      'COPY_TARGET_ACCOUNT',
      'COPY_TARGET_PREFIX',
      'COPY_TARGET_OUTSIDE_SCOPE',
      'COPY_TARGET_OVERLAP',
      'TARGET_BUCKET_NOT_VERSIONED',
    ]) {
      expect(refusalMessageKey(code)).toMatch(/^CONNECTORS\.COPY_TARGET\.REFUSAL\./);
    }
    expect(refusalMessageKey('INVALID_CONFIG')).toBeUndefined();
  });
});

describe('the sync engine', () => {
  it('follows the declaration: a polling type syncs in its worker', () => {
    expect(syncEngine({ capabilities: ['browse', 'sync'] })).toBe('batch');
    expect(syncEngine({ capabilities: ['poll', 'sources', 'sync'] })).toBe('worker');
    expect(syncEngine({ capabilities: ['poll', 'sources'] })).toBeNull();
    expect(canSyncSources({ capabilities: ['poll', 'sources', 'sync'] })).toBe(true);
    expect(canSyncSources({ capabilities: ['poll', 'sync'] })).toBe(false);
    expect(canSyncSources({ capabilities: ['browse', 'sources', 'sync'] })).toBe(false);
  });
});

describe('a delete refused for its copiers', () => {
  it('reads the copying connectors from the refusal', () => {
    const error = new ApiError({
      status: 409,
      error: {
        code: 'CONNECTOR_TARGETED' as never,
        message: 'x',
        correlationId: 'c',
        timestamp: 't',
        details: [{ connectorId: 'a' }, { connectorId: 'b' }, {}] as unknown as Record<
          string,
          unknown
        >,
      },
    });
    expect(targetedBy(error)).toEqual(['a', 'b']);
    expect(targetedBy(new Error('other'))).toBeNull();
  });
});

describe('newCopyFolder', () => {
  it('gives each connector its own folder under its type', () => {
    expect(newCopyFolder('box', () => new Uint8Array([0x0a, 0xb0, 0x01, 0xff]))).toBe(
      'box/0ab001ff'
    );
    expect(newCopyFolder('', () => new Uint8Array([1, 2, 3, 4]))).toBe('01020304');
    expect(newCopyFolder('box')).toMatch(/^box\/[0-9a-f]{8}$/);
    expect(newCopyFolder('box')).not.toBe(newCopyFolder('box'));
  });

  it('keeps the folder levels in the suggested path, without empty or dot parts', () => {
    const intake = connectorRow({ ownership: 'managed' });
    expect(suggestedCopyPrefix(intake, 'tenant-1', 'box/0ab001ff')).toBe(
      'shared/tenant-1/box/0ab001ff/'
    );
    expect(suggestedCopyPrefix(intake, 'tenant-1', '../box//x')).toBe('shared/tenant-1/box/x/');
  });
});
