/**
 * A made-up copying type shaped like the Box declaration
 * (`extensions/connectors/box/1.0.0/template.yaml`): bound to a signed-in integration,
 * polled, browsable, watching sources and syncing in its own worker, and writing its
 * copies into another connector's bucket (`copy_target`).
 */
import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import type { Connector, ConnectorTypeEntry } from '../types';

const descriptors = (list: Array<Record<string, unknown>>) =>
  list as unknown as NodeFieldDescriptor[];

export const COPYING_ENTRY: ConnectorTypeEntry = {
  connectorType: 'copier',
  version: '1.0.0',
  name: 'copier-connector',
  displayName: 'Copier',
  description: 'Copies files into a bucket',
  releaseDate: '2026-12-01',
  declared: true,
  parameters: descriptors([
    {
      name: 'integrationId',
      type: 'integration_reference',
      label: 'Account',
      required: true,
      integrationType: 'storage_connector',
      provider: 'copier',
    },
    {
      name: 'destinationConnectorId',
      type: 'text',
      label: 'Destination connector',
      description: 'The S3 connector whose bucket receives the copies.',
      required: true,
      maxLength: 128,
    },
    {
      name: 'destinationPrefix',
      type: 'text',
      label: 'Destination path',
      description: 'The path in that bucket the copies are written under, ending in /.',
      required: true,
      maxLength: 512,
    },
  ]),
  sourceParameters: [],
  capabilities: ['poll', 'browse', 'sources', 'sync'],
  immutableParameters: ['integrationId', 'destinationConnectorId', 'destinationPrefix'],
  copyTarget: {
    connector: 'destinationConnectorId',
    prefix: 'destinationPrefix',
    targetTypes: ['s3'],
  },
  configSchema: {
    type: 'object',
    properties: {
      integrationId: { type: 'string' },
      destinationConnectorId: { type: 'string', maxLength: 128 },
      destinationPrefix: { type: 'string', maxLength: 512 },
    },
    required: ['integrationId', 'destinationConnectorId', 'destinationPrefix'],
    additionalProperties: false,
  },
  sourceConfigSchema: { type: 'object', properties: {}, additionalProperties: false },
  defaults: {},
  sourceDefaults: {},
};

/** A connector row as the list serves it. */
export function connectorRow(overrides: Partial<Connector> = {}): Connector {
  return {
    connectorId: 'conn-x',
    tenantId: 'tenant-1',
    name: 'Connector',
    connectorType: 's3',
    status: 'active',
    config: {},
    capabilities: ['browse', 'sync', 'upload'],
    ownership: 'customer',
    objectCount: 0,
    totalSize: 0,
    createdAt: '2026-01-01T00:00:00Z',
    ...overrides,
  } as Connector;
}

/** The tenant's connectors: the managed intake, a customer bucket, and two that cannot be targets. */
export const TARGET_CONNECTORS: Connector[] = [
  connectorRow({
    connectorId: 'conn-intake',
    name: 'Intake',
    ownership: 'managed',
    config: { bucketName: 'intake-bucket' },
  }),
  connectorRow({
    connectorId: 'conn-archive',
    name: 'Archive',
    config: { bucketName: 'archive-bucket', prefix: 'media/' },
  }),
  connectorRow({
    connectorId: 'conn-cross',
    name: 'Cross account',
    config: { bucketName: 'other', iamRoleArn: 'arn:aws:iam::123456789012:role/x' },
  }),
  connectorRow({
    connectorId: 'conn-feed',
    name: 'A feed',
    connectorType: 'feed',
    capabilities: ['poll'],
  }),
];
