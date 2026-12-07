/**
 * The S3 4.0.0 declaration as `GET /connectors/catalog` serves it.
 *
 * Translated by hand from `extensions/connectors/s3/4.0.0/template.yaml` into the
 * catalog wire shape: each parameter in the node descriptor shape with camelCase keys
 * (only the keys the template declares, plus `name`, `type`, `label`, `required`), the
 * JSON Schema the connectors service generates (unknown keys refused at every group
 * depth) and the declared defaults applied to `{}`.
 */

import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import type { Connector, ConnectorDetail, ConnectorTypeEntry } from '../types';

const descriptors = (list: Array<Record<string, unknown>>) =>
  list as unknown as NodeFieldDescriptor[];

export const S3_ENTRY: ConnectorTypeEntry = {
  connectorType: 's3',
  version: '4.0.0',
  name: 's3-connector',
  displayName: 'Amazon S3',
  description: 'S3 Connector - declared settings, read from CONNECTOR_CONFIG',
  releaseDate: '2026-10-19',
  declared: true,
  parameters: descriptors([
    {
      name: 'bucketName',
      type: 'select',
      label: 'Bucket',
      description: 'The bucket this connector watches.',
      required: true,
      optionsSource:
        'api:/connectors/available-buckets?fields=name,name&sets=bucketRegion:region,bucketAccountId:accountId',
      optionsStrict: false,
      minLength: 3,
      maxLength: 63,
      pattern: '^[a-z0-9][a-z0-9.\\-]{1,61}[a-z0-9]$',
    },
    {
      name: 'bucketRegion',
      type: 'text',
      label: 'Region',
      description: "The bucket's region. Detected from the bucket when left empty.",
      required: false,
      maxLength: 25,
      pattern: '^[a-z]{2}(-[a-z]+)+-[0-9]+$',
    },
    {
      name: 'bucketAccountId',
      type: 'text',
      label: 'Account',
      description: "The AWS account that owns the bucket. Empty means this deployment's account.",
      required: false,
      pattern: '^[0-9]{12}$',
    },
    {
      name: 'prefix',
      type: 'text',
      label: 'Prefix',
      description: 'Watch only keys under this prefix. Empty watches the whole bucket.',
      required: false,
      maxLength: 1024,
    },
    {
      name: 'iamRoleArn',
      type: 'text',
      label: 'Access role',
      description:
        "A role in the bucket's account that Media Lake assumes to read the bucket. Empty uses this deployment's own access.",
      required: false,
      maxLength: 2048,
      pattern: '^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$',
    },
    {
      name: 'uploadPermission',
      type: 'select',
      label: 'Uploads',
      description: 'Read and write lets people upload into this bucket through Media Lake.',
      required: false,
      default: 'read_only',
      options: [
        { value: 'read_only', label: 'Read only' },
        { value: 'read_write', label: 'Read and write' },
      ],
    },
    {
      name: 'prefixFilter',
      type: 'group',
      label: 'Key filter',
      description:
        'An object is ingested when its key matches an include pattern (or include is empty) and no exclude pattern. A pattern without *, ? or [ is a key prefix.',
      required: false,
      // Children are served with only the keys they declare (no `required: false`).
      children: [
        {
          name: 'include',
          type: 'array',
          items: 'text',
          label: 'Include',
          default: [],
          maxItems: 100,
        },
        {
          name: 'exclude',
          type: 'array',
          items: 'text',
          label: 'Exclude',
          default: [],
          maxItems: 100,
        },
      ],
    },
    {
      name: 'dedupStrategy',
      type: 'select',
      label: 'Duplicate handling',
      description: "What happens when an object's content matches an asset Media Lake already has.",
      required: false,
      default: 'link_and_review',
      options: [
        { value: 'link_and_review', label: 'Link and send for review' },
        { value: 'link_auto_accept', label: 'Link automatically' },
        { value: 'independent_copy', label: 'Keep an independent copy' },
        { value: 'merge', label: 'Merge into the existing asset' },
        { value: 'prevent', label: 'Refuse the duplicate' },
      ],
    },
    {
      name: 'maxConcurrency',
      type: 'number',
      label: 'Maximum concurrency',
      description: 'The most batches processed at once. Empty leaves it to Lambda.',
      required: false,
      integer: true,
      min: 2,
      max: 100,
    },
    {
      name: 'fullSyncSchedule',
      type: 'text',
      label: 'Full sync schedule',
      description:
        'Six cron fields in UTC, such as 0 3 * * ? * for every day at 03:00. Empty runs no scheduled full sync.',
      required: false,
      maxLength: 256,
      pattern: '^\\S+( \\S+){5}$',
    },
  ]),
  sourceParameters: [],
  capabilities: ['browse', 'sync', 'upload'],
  immutableParameters: [
    'bucketName',
    'bucketRegion',
    'bucketAccountId',
    'prefix',
    'iamRoleArn',
    'uploadPermission',
  ],
  configSchema: {
    type: 'object',
    properties: {
      bucketName: {
        type: 'string',
        minLength: 3,
        maxLength: 63,
        pattern: '^[a-z0-9][a-z0-9.\\-]{1,61}[a-z0-9]$',
      },
      bucketRegion: { type: 'string', maxLength: 25, pattern: '^[a-z]{2}(-[a-z]+)+-[0-9]+$' },
      bucketAccountId: { type: 'string', pattern: '^[0-9]{12}$' },
      prefix: { type: 'string', maxLength: 1024 },
      iamRoleArn: {
        type: 'string',
        maxLength: 2048,
        pattern: '^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$',
      },
      uploadPermission: {
        type: 'string',
        enum: ['read_only', 'read_write'],
        default: 'read_only',
      },
      prefixFilter: {
        type: 'object',
        properties: {
          include: { type: 'array', items: { type: 'string' }, maxItems: 100, default: [] },
          exclude: { type: 'array', items: { type: 'string' }, maxItems: 100, default: [] },
        },
        additionalProperties: false,
      },
      dedupStrategy: {
        type: 'string',
        enum: ['link_and_review', 'link_auto_accept', 'independent_copy', 'merge', 'prevent'],
        default: 'link_and_review',
      },
      maxConcurrency: { type: 'integer', minimum: 2, maximum: 100 },
      fullSyncSchedule: { type: 'string', maxLength: 256, pattern: '^\\S+( \\S+){5}$' },
    },
    required: ['bucketName'],
    additionalProperties: false,
  },
  sourceConfigSchema: { type: 'object', properties: {}, additionalProperties: false },
  defaults: {
    uploadPermission: 'read_only',
    prefixFilter: { include: [], exclude: [] },
    dedupStrategy: 'link_and_review',
  },
  sourceDefaults: {},
};

export const FEED_ENDPOINT = 'https://feed.example.test/v1';

/**
 * A made-up second type that shares nothing with S3 — bound to an integration, polled,
 * neither browsable nor syncable — so a test on it proves a surface reads whatever a
 * type declares instead of knowing S3.
 */
export const FEED_ENTRY: ConnectorTypeEntry = {
  connectorType: 'feed',
  version: '1.0.0',
  name: 'feed-connector',
  displayName: 'Feed',
  description: 'A polled feed',
  releaseDate: '2026-10-19',
  declared: true,
  parameters: descriptors([
    {
      name: 'integrationId',
      type: 'integration_reference',
      label: 'Store',
      required: true,
      integrationType: 'storage_connector',
      provider: 'feed',
    },
    {
      name: 'endpoint',
      type: 'text',
      label: 'Endpoint',
      required: true,
      maxLength: 2048,
      pattern: '^https://\\S+$',
    },
    {
      name: 'pollSeconds',
      type: 'number',
      label: 'Poll interval (seconds)',
      required: false,
      integer: true,
      min: 1,
      max: 600,
      default: 60,
    },
  ]),
  sourceParameters: [],
  capabilities: ['poll'],
  immutableParameters: ['integrationId', 'endpoint'],
  configSchema: {
    type: 'object',
    properties: {
      integrationId: { type: 'string' },
      endpoint: { type: 'string', maxLength: 2048, pattern: '^https://\\S+$' },
      pollSeconds: { type: 'integer', minimum: 1, maximum: 600, default: 60 },
    },
    required: ['integrationId', 'endpoint'],
    additionalProperties: false,
  },
  sourceConfigSchema: { type: 'object', properties: {}, additionalProperties: false },
  defaults: { pollSeconds: 60 },
  sourceDefaults: {},
};

/**
 * A live-source type shaped like the TAMS declaration
 * (`extensions/connectors/tams/1.0.0/template.yaml`): bound to a TAMS integration,
 * polled, watching sources and serving the read route — no browse, sync or upload.
 */
export const TAMS_ENTRY: ConnectorTypeEntry = {
  connectorType: 'tams',
  version: '1.0.0',
  name: 'tams-connector',
  displayName: 'TAMS media store',
  description:
    'TAMS Connector - watches many Sources as live and on-demand assets; serves source reads',
  releaseDate: '2026-10-23',
  declared: true,
  parameters: descriptors([
    {
      name: 'integrationId',
      type: 'integration_reference',
      label: 'Store',
      description: "The TAMS integration holding the store's endpoint and client credentials.",
      required: true,
      integrationType: 'storage_connector',
      provider: 'tams',
    },
    {
      name: 'completeAfterSeconds',
      type: 'number',
      label: 'Complete after (seconds)',
      description:
        'A source with no new media for this long is complete and plays on demand. New media reopens it.',
      required: false,
      integer: true,
      min: 60,
      max: 604800,
      default: 3600,
    },
  ]),
  sourceParameters: [],
  capabilities: ['poll', 'sources', 'read_range'],
  immutableParameters: ['integrationId'],
  configSchema: {
    type: 'object',
    properties: {
      integrationId: { type: 'string' },
      completeAfterSeconds: { type: 'integer', minimum: 60, maximum: 604800, default: 3600 },
    },
    required: ['integrationId'],
    additionalProperties: false,
  },
  sourceConfigSchema: { type: 'object', properties: {}, additionalProperties: false },
  defaults: { completeAfterSeconds: 3600 },
  sourceDefaults: {},
};

/**
 * The TAMS declaration with derived-asset sources (`extensions/connectors/tams/1.0.0/template.yaml`):
 * the base settings plus
 * "Create TAMS sources for derived assets" and the write integration it needs, which is
 * shown only with the switch on. Their labels are i18n keys, as the template declares.
 */
export const TAMS_DECLARED_ENTRY: ConnectorTypeEntry = {
  ...TAMS_ENTRY,
  version: '1.0.0',
  parameters: descriptors([
    ...(TAMS_ENTRY.parameters as unknown as Array<Record<string, unknown>>),
    {
      name: 'createDerivedAssetSources',
      type: 'boolean',
      label: 'CONNECTOR_PARAMETERS.TAMS.CREATE_DERIVED_ASSET_SOURCES.LABEL',
      description: 'CONNECTOR_PARAMETERS.TAMS.CREATE_DERIVED_ASSET_SOURCES.DESCRIPTION',
      required: false,
      default: false,
    },
    {
      name: 'writeIntegrationId',
      type: 'integration_reference',
      label: 'CONNECTOR_PARAMETERS.TAMS.WRITE_INTEGRATION.LABEL',
      description: 'CONNECTOR_PARAMETERS.TAMS.WRITE_INTEGRATION.DESCRIPTION',
      required: false,
      integrationType: 'storage_connector',
      provider: 'tams',
      authMethods: ['oauth2_client_credentials'],
      visibleWhen: { field: 'createDerivedAssetSources', equals: true },
    },
  ]),
  capabilities: ['poll', 'sources', 'read_range', 'create_derived_asset_sources'],
  configSchema: {
    type: 'object',
    properties: {
      integrationId: { type: 'string' },
      completeAfterSeconds: { type: 'integer', minimum: 60, maximum: 604800, default: 3600 },
      createDerivedAssetSources: { type: 'boolean', default: false },
      writeIntegrationId: { type: 'string' },
    },
    required: ['integrationId'],
    additionalProperties: false,
  },
  defaults: { completeAfterSeconds: 3600, createDerivedAssetSources: false },
};

/** A version that predates the declared model: listed, never offered for creation. */
export const UNDECLARED_ENTRY: ConnectorTypeEntry = {
  ...S3_ENTRY,
  connectorType: 'legacy',
  version: '1.0.0',
  name: 'legacy-connector',
  declared: false,
  parameters: [],
  capabilities: [],
  immutableParameters: [],
  configSchema: null,
  sourceConfigSchema: null,
  defaults: {},
};

const declarationOf = (entry: ConnectorTypeEntry) => ({
  declared: entry.declared,
  parameters: entry.parameters,
  sourceParameters: entry.sourceParameters,
  capabilities: entry.capabilities,
  immutableParameters: entry.immutableParameters,
  configSchema: entry.configSchema,
  sourceConfigSchema: entry.sourceConfigSchema,
  defaults: entry.defaults,
  sourceDefaults: entry.sourceDefaults,
});

/** An S3 connector's detail, as `GET /connectors/{id}` serves it. */
export function s3Connector(overrides: Partial<ConnectorDetail> = {}): ConnectorDetail {
  return {
    connectorId: 'conn-s3',
    tenantId: 'tenant-1',
    name: 'Production Media',
    description: 'Main production media bucket',
    connectorType: 's3',
    status: 'active',
    config: {
      bucketName: 'prod-media-bucket',
      bucketRegion: 'us-east-1',
      uploadPermission: 'read_write',
      prefixFilter: { include: ['media/'], exclude: ['media/tmp/'] },
      dedupStrategy: 'link_and_review',
      maxConcurrency: 10,
    },
    capabilities: ['browse', 'sync', 'upload'],
    ownership: 'customer',
    hasQueue: true,
    connectorRoleArn: 'arn:aws:iam::123456789012:role/ex-dev-connector-abc12345-role',
    objectCount: 12450,
    totalSize: 5000000000,
    deployedVersion: 's3#4.0.0',
    createdAt: '2025-01-01T00:00:00Z',
    updatedAt: '2025-01-15T10:30:00Z',
    satelliteMode: false,
    createdBy: 'user-1',
    declaration: declarationOf(S3_ENTRY),
    ...overrides,
  };
}

/** A connector of the made-up `feed` type, as `GET /connectors/{id}` serves it. */
export function feedConnector(overrides: Partial<ConnectorDetail> = {}): ConnectorDetail {
  return {
    connectorId: 'conn-feed',
    tenantId: 'tenant-1',
    name: 'Newsroom feed',
    connectorType: 'feed',
    status: 'active',
    config: { integrationId: 'int-feed', endpoint: FEED_ENDPOINT, pollSeconds: 60 },
    capabilities: ['poll'],
    ownership: 'customer',
    hasQueue: false,
    objectCount: 0,
    totalSize: 0,
    deployedVersion: 'feed#1.0.0',
    createdAt: '2026-10-19T00:00:00Z',
    updatedAt: '2026-10-19T00:00:00Z',
    satelliteMode: false,
    createdBy: 'user-1',
    declaration: declarationOf(FEED_ENTRY),
    ...overrides,
  };
}

/** A connector as the list serves it: the detail without its declaration. */
export function listRow(detail: ConnectorDetail): Connector {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { declaration, createdBy, versionDeployedAt, healthCheck, ...summary } = detail;
  return summary;
}

/** A TAMS connector with derived-asset sources, as `GET /connectors/{id}` serves it. */
export function tamsDerivedConnector(overrides: Partial<ConnectorDetail> = {}): ConnectorDetail {
  return tamsConnector({
    config: {
      integrationId: 'int-tams',
      completeAfterSeconds: 3600,
      createDerivedAssetSources: false,
    },
    capabilities: ['poll', 'sources', 'read_range', 'create_derived_asset_sources'],
    deployedVersion: 'tams#1.0.0',
    declaration: declarationOf(TAMS_DECLARED_ENTRY),
    ...overrides,
  });
}

/** A connector of the TAMS-like live-source type, as `GET /connectors/{id}` serves it. */
export function tamsConnector(overrides: Partial<ConnectorDetail> = {}): ConnectorDetail {
  return {
    connectorId: 'conn-tams',
    tenantId: 'tenant-1',
    name: 'Studio store',
    connectorType: 'tams',
    status: 'active',
    config: { integrationId: 'int-tams', completeAfterSeconds: 3600 },
    capabilities: ['poll', 'sources', 'read_range'],
    ownership: 'customer',
    hasQueue: false,
    objectCount: 0,
    totalSize: 0,
    deployedVersion: 'tams#1.0.0',
    createdAt: '2026-10-23T00:00:00Z',
    updatedAt: '2026-10-23T00:00:00Z',
    satelliteMode: false,
    createdBy: 'user-1',
    declaration: declarationOf(TAMS_ENTRY),
    ...overrides,
  };
}
