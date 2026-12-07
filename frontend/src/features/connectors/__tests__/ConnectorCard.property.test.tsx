/**
 * ConnectorCard Property Tests
 *
 * Property-based tests for the ConnectorCard component, on the declared-settings
 * contract: the identity rows come from the type's declaration and `config`, and the
 * actions from the connector's capabilities.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { render, cleanup } from '@testing-library/react';
import type { Capability, Connector, ConnectorStatus } from '../types';
import { S3_ENTRY } from './catalogFixtures';

vi.mock('../api', () => ({
  useConnectorTypeEntry: (type: string) => (type === 's3' ? S3_ENTRY : undefined),
}));

import { ConnectorCard, getStatusColor, getConnectorTypeIcon } from '../components/ConnectorCard';

afterEach(() => {
  cleanup();
});

const connectorTypes = ['s3', 'ftp', 'not-in-the-catalog'];
const connectorStatuses: ConnectorStatus[] = ['active', 'inactive', 'error', 'syncing'];
const capabilityLists: Capability[][] = [[], ['poll'], ['browse', 'sync', 'upload'], ['sync']];

const validDateArb = fc
  .integer({ min: 1577836800000, max: 1767225599000 })
  .map((ms) => new Date(ms).toISOString());

const bucketArb = fc.stringMatching(/^[a-z0-9][a-z0-9-]{3,20}[a-z0-9]$/);

const connectorArb = (): fc.Arbitrary<Connector> =>
  fc.record({
    connectorId: fc.uuid(),
    tenantId: fc.uuid(),
    name: fc.string({ minLength: 1, maxLength: 30 }),
    description: fc.option(fc.string({ minLength: 1, maxLength: 100 }), { nil: undefined }),
    connectorType: fc.constant('s3'),
    status: fc.constantFrom(...connectorStatuses),
    config: fc.record({
      bucketName: bucketArb,
      bucketRegion: fc.constantFrom('us-east-1', 'us-west-2', 'eu-west-1'),
    }),
    capabilities: fc.constantFrom(...capabilityLists),
    ownership: fc.constantFrom('customer' as const, 'managed' as const),
    objectCount: fc.integer({ min: 0, max: 100000 }),
    totalSize: fc.integer({ min: 0, max: 1000000000 }),
    createdAt: validDateArb,
    updatedAt: validDateArb,
  }) as fc.Arbitrary<Connector>;

const mockHandlers = {
  onSync: vi.fn(),
  onEdit: vi.fn(),
  onDelete: vi.fn(),
  onTest: vi.fn(),
  onUpgrade: vi.fn(),
};

const settingRow = (container: HTMLElement, path: string) =>
  container.querySelector(`[data-setting="${path}"]`)?.textContent ?? null;

describe('ConnectorCard Property Tests', () => {
  it('Required fields rendering', () => {
    fc.assert(
      fc.property(connectorArb(), (connector) => {
        const { container, getByTestId } = render(
          <ConnectorCard connector={connector} {...mockHandlers} />
        );

        expect(getByTestId('connector-name').textContent).toBe(connector.name);
        expect(getByTestId('connector-type-icon')).toBeTruthy();
        expect(getByTestId('connector-status').textContent?.toLowerCase()).toBe(
          connector.status.toLowerCase()
        );
        // The identity, labelled by the declaration and valued from `config`.
        expect(settingRow(container, 'bucketName')).toBe(`Bucket${connector.config.bucketName}`);
        expect(settingRow(container, 'bucketRegion')).toBe(
          `Region${connector.config.bucketRegion}`
        );
        expect(getByTestId('connector-last-updated')).toBeTruthy();

        cleanup();
      }),
      { numRuns: 100 }
    );
  });

  it('Optional description rendering', () => {
    fc.assert(
      fc.property(fc.boolean(), (hasDescription) => {
        const connector: Connector = {
          connectorId: 'test-id',
          tenantId: 'tenant-1',
          name: 'test-connector',
          description: hasDescription ? 'This is a test description' : undefined,
          connectorType: 's3',
          status: 'active',
          config: { bucketName: 'test-bucket', bucketRegion: 'us-east-1' },
          capabilities: ['browse', 'sync', 'upload'],
          ownership: 'customer',
          objectCount: 0,
          totalSize: 0,
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
        };

        const { queryByTestId } = render(<ConnectorCard connector={connector} {...mockHandlers} />);
        const descEl = queryByTestId('connector-description');

        if (hasDescription) {
          expect(descEl).toBeTruthy();
          expect(descEl?.textContent).toBe(connector.description);
        } else {
          expect(descEl).toBeNull();
        }

        cleanup();
      }),
      { numRuns: 100 }
    );
  });

  it('Actions follow capabilities and ownership, never the type', () => {
    fc.assert(
      fc.property(connectorArb(), (connector) => {
        const { queryByTestId } = render(<ConnectorCard connector={connector} {...mockHandlers} />);

        expect(!!queryByTestId('connector-sync-btn')).toBe(connector.capabilities.includes('sync'));
        expect(!!queryByTestId('connector-test-btn')).toBe(
          connector.capabilities.includes('browse')
        );
        expect(!!queryByTestId('connector-delete-btn')).toBe(connector.ownership !== 'managed');
        expect(queryByTestId('connector-edit-btn')).toBeTruthy();

        cleanup();
      }),
      { numRuns: 100 }
    );
  });

  it('Status badge color mapping', () => {
    fc.assert(
      fc.property(fc.constantFrom(...connectorStatuses), (status) => {
        const color = getStatusColor(status);
        switch (status) {
          case 'active':
            expect(color).toBe('success');
            break;
          case 'inactive':
            expect(color).toBe('default');
            break;
          case 'error':
            expect(color).toBe('danger');
            break;
          case 'syncing':
            expect(color).toBe('accent');
            break;
        }
      }),
      { numRuns: 100 }
    );
  });

  it('Connector type icon mapping', () => {
    fc.assert(
      fc.property(fc.constantFrom(...connectorTypes), (type) => {
        const icon = getConnectorTypeIcon(type);
        expect(icon).toBeTruthy();
      }),
      { numRuns: 100 }
    );
  });
});
