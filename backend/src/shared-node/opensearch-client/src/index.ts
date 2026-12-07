/**
 * @medialake/opensearch-client — SigV4-signed OpenSearch client for Media Lake Node.js Lambda services.
 *
 * TypeScript equivalent of the Python opensearch-client Lambda layer.
 *
 * Usage:
 *   import { createOpenSearchClient, search, indexDocument } from '@medialake/opensearch-client';
 *   import { createIndex, indexExists } from '@medialake/opensearch-client';
 */

// Client
export {
    createOpenSearchClient,
    search,
    indexDocument,
    deleteDocument,
    bulkOperation,
} from './client.js';
export type {
    OpenSearchClientConfig,
    SearchResult,
    SearchOptions,
    IndexDocumentOptions,
    DeleteDocumentOptions,
    BulkOperationOptions,
    BulkOperation,
} from './client.js';

// Index helpers
export {
    createIndex,
    indexExists,
    deleteIndex,
    updateMappings,
    reindex,
    getMapping,
} from './index-helpers.js';
export type {
    IndexSettings,
    IndexMapping,
    FieldMapping,
    CreateIndexOptions,
    UpdateMappingsOptions,
    ReindexOptions,
} from './index-helpers.js';
