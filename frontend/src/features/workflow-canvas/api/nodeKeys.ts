/**
 * Node Service Query Keys
 *
 * Query key factory for the Nodes Service API, following the project's
 * `createQueryKeys` pattern from `@/shared/api`.
 */

import { createQueryKeys } from '@/shared/api';
import type { NodeFilters } from './nodeTypes';

export const nodeKeys = createQueryKeys<NodeFilters>('nodes');

/**
 * Query keys for workflow-canvas-scoped resources that are not the Nodes
 * Service itself — e.g. dynamic `api:`-backed field option lists rendered
 * inside node config forms.
 */
export const workflowCanvasKeys = createQueryKeys('workflow-canvas');
