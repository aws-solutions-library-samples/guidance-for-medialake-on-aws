/**
 * @medialake/neptune-client — Gremlin graph client for Media Lake Node.js Lambda services.
 *
 * TypeScript equivalent of the Python neptune-client Lambda layer.
 *
 * Usage:
 *   import { createNeptuneClient, getTraversalSource, submitQuery } from '@medialake/neptune-client';
 *   import { addVertex, addEdge, findNeighbors } from '@medialake/neptune-client';
 */

// Client
export {
    createNeptuneClient,
    getTraversalSource,
    submitQuery,
    closeClient,
} from './client.js';
export type {
    NeptuneClientConfig,
    TraversalResult,
    SubmitQueryOptions,
} from './client.js';

// Query helpers
export {
    addVertex,
    addEdge,
    findVertices,
    findNeighbors,
    findPaths,
    deleteVertex,
    deleteEdge,
} from './query-helpers.js';
export type {
    VertexProperties,
    EdgeProperties,
    FindVerticesOptions,
    FindNeighborsOptions,
    FindPathOptions,
    PathResult,
} from './query-helpers.js';
