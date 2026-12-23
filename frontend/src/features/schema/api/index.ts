/**
 * Schema Service API hooks — fields, blocks and block majors.
 *
 * **Hand-rolled rather than `createResourceHooks`**, for the same reason the users-admin
 * list is: the factory constrains its entity to `BaseEntity`, which requires `tenantId`,
 * `createdAt` and `updatedAt`. A `Field` returns none of those (ownership is
 * `ownerTenantId`, and a field carries no timestamps).
 * Declaring them anyway to satisfy the constraint would put three keys in the type that the
 * API never sends — a lie the compiler would then help propagate.
 *
 * **Block majors** are not a collection: they are addressed under their block and their
 * lifecycle is four verbs, not a PATCH. Publishing answers **200** with the active major; the
 * indexes service then maps it into every tenant's content index.
 *
 * No path here starts with a slash: the client is `ky` with a `prefixUrl`, which throws on
 * one.
 */

import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';

import {
  api,
  ApiError,
  createQueryKeys,
  type ApiListResponse,
  type ApiResponse,
} from '@/shared/api';
import { logger } from '@/utils/logger';

import { anyPending, fieldIndexStates, PENDING_REFETCH_MS } from '../indexReadiness';

import type {
  BlockConfig,
  BlockImpact,
  BlockIndexState,
  BlockPlane,
  BlockScope,
  BlockVersion,
  ContentMappingItem,
  ContentPathReadiness,
  CopyBlockInput,
  CopyBlockResult,
  CreateBlockInput,
  CreateFieldInput,
  DraftContent,
  FieldIndexState,
  PublishPlan,
  SchemaBlock,
  SchemaField,
  SchemaFilters,
  UpdateBlockConfigInput,
  UpdateBlockInput,
  UpdateFieldInput,
} from '../types';

export {
  SCHEMA_ERRORS,
  schemaErrorCode,
  schemaErrorMessage,
  schemaErrorStatus,
  type SchemaErrorCode,
} from './errors';

const FIELDS_PATH = 'schemas/fields';
const BLOCKS_PATH = 'schemas/blocks';

/** Server caps at 200; 50 is what the grid loads per page. */
export const SCHEMA_PAGE_SIZE = 50;

export const schemaFieldKeys = createQueryKeys<SchemaFilters>('schema-fields');
export const schemaBlockKeys = createQueryKeys<SchemaFilters>('schema-blocks');

/** Server-side list parameters. Multi-valued filters are sent comma-joined. */
export interface SchemaListOptions {
  pageSize?: number;
  status?: string;
  search?: string;
  /** Blocks only: `plane=asset,segment`. */
  plane?: readonly string[];
  /** Blocks only: `scope=collection`. */
  scope?: readonly string[];
  /** Fields only: `type=string,enum`. */
  type?: readonly string[];
  /** `field` or `-field`; the backend refuses an unknown key with 422. */
  sort?: string;
}

/**
 * The `sort` query value for a grid's server sort selection: the field, `-`-prefixed for
 * descending. `undefined` (no parameter at all) means "the server's default order".
 */
export function toSortParam(
  selection: { field: string; order: 'asc' | 'desc' } | undefined
): string | undefined {
  if (!selection) return undefined;
  return selection.order === 'desc' ? `-${selection.field}` : selection.field;
}

/**
 * One cursor-paged infinite list, shared by all three collections.
 *
 * Keyed UNDER `lists()` so the plain `invalidateQueries({ queryKey: keys.lists() })` that
 * every mutation below performs prefix-matches it. Getting that wrong is how a create
 * succeeds and the grid does not move.
 *
 * Every filter and the sort are SERVER parameters (`search`, `plane`, `type`, `sort`), so a
 * narrowed or reordered grid is the catalog narrowed or reordered — not the pages that
 * happened to be loaded. Each is part of the query key, so a change starts a fresh cursor.
 */
function useV2InfiniteList<T>(
  keys: ReturnType<typeof createQueryKeys<SchemaFilters>>,
  basePath: string,
  options?: SchemaListOptions
) {
  const pageSize = options?.pageSize ?? SCHEMA_PAGE_SIZE;
  const status = options?.status && options.status !== 'ALL' ? options.status : undefined;
  const search = options?.search?.trim() || undefined;
  const plane = options?.plane?.length ? [...options.plane].sort().join(',') : undefined;
  const scope = options?.scope?.length ? [...options.scope].sort().join(',') : undefined;
  const type = options?.type?.length ? [...options.type].sort().join(',') : undefined;
  const sort = options?.sort || undefined;

  // `TData` is left as the default (`InfiniteData<ApiListResponse<T>>`) rather than widened
  // to `unknown`: `useInfiniteListAdapter` reads `data.pages[].data.items`, so an `unknown`
  // here compiles at the call site only by casting the shape away.
  return useInfiniteQuery({
    queryKey: [...keys.lists(), 'infinite', { pageSize, status, search, plane, scope, type, sort }],
    queryFn: async ({ pageParam }: { pageParam: string | undefined }) => {
      const params = new URLSearchParams({ pageSize: String(pageSize) });
      if (pageParam) params.set('cursor', pageParam);
      if (status) params.set('status', status);
      if (search) params.set('search', search);
      if (plane) params.set('plane', plane);
      if (scope) params.set('scope', scope);
      if (type) params.set('type', type);
      if (sort) params.set('sort', sort);
      return api.get<ApiListResponse<T>>(`${basePath}?${params.toString()}`);
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage: ApiListResponse<T>) =>
      lastPage.data.pagination.hasMore
        ? (lastPage.data.pagination.nextCursor ?? undefined)
        : undefined,
    // Every keystroke of a debounced search is a new query key, so without this the grid has
    // no data for the round trip and empties out and back — which reads as the list
    // reloading rather than narrowing.
    placeholderData: keepPreviousData,
    staleTime: 30 * 1000,
  });
}

// Optimistic concurrency (ETag / If-Match)

/**
 * A detail read together with the `ETag` the server sent for it.
 *
 * This is what the query CACHE holds for every detail read below; the hooks `select` the
 * record out, so a page reads `data` as the plain entity. The ETag stays in the cache, where
 * each mutation reads it at the moment it fires — always the latest one, never a value a
 * closure captured before a refetch.
 */
export interface Versioned<T> {
  record: T;
  etag: string | null;
}

/** Why a conditional write was refused, or `null` when the error is something else. */
export type PreconditionFailure = 'stale' | 'missing';

/**
 * Classify a refused conditional write.
 *
 * * **412 (`SCHEMA-060`) — `stale`**: the resource changed after it was read. The mutation
 *   hooks have already refetched it by the time a caller sees this.
 * * **428 (`SCHEMA-061`) — `missing`**: no usable `If-Match` was sent. Every write here sends
 *   one, so this means the read carried no readable `ETag`.
 */
export function preconditionFailure(error: unknown): PreconditionFailure | null {
  if (!ApiError.isApiError(error)) return null;
  if (error.status === 412) return 'stale';
  if (error.status === 428) return 'missing';
  return null;
}

/**
 * GET through the raw client so the response headers survive.
 *
 * `api.get` resolves to the parsed body only. `api.raw()` is the same configured ky instance
 * — auth, correlation ids and error normalisation all apply — but resolves to the Response.
 */
async function getVersioned<T>(path: string): Promise<Versioned<T>> {
  const response = await api.raw().get(path);
  const body = await response.json<ApiResponse<T>>();
  return { record: body.data, etag: response.headers.get('ETag') };
}

/**
 * A conditional write. `If-Match` is sent whenever an ETag is known, and callers always
 * resolve one first (`currentEtag`), so only a read that carried no `ETag` goes without and is
 * refused by the server with a 428.
 */
async function sendConditional<T>(
  method: 'post' | 'put' | 'patch' | 'delete',
  path: string,
  json: unknown,
  etag: string | null | undefined
): Promise<Versioned<T | undefined>> {
  const response = await api.raw()[method](path, {
    ...(json === undefined ? {} : { json }),
    ...(etag ? { headers: { 'If-Match': etag } } : {}),
  });
  const hasBody = response.status !== 204 && response.headers.get('content-length') !== '0';
  const body = hasBody ? await response.json<ApiResponse<T>>() : undefined;
  return { record: body?.data, etag: response.headers.get('ETag') };
}

type QueryClient = ReturnType<typeof useQueryClient>;

/**
 * The current ETag for a detail read, fetching the read first when it is not cached.
 *
 * `ensureQueryData` rather than a bare cache read, so a write issued before its detail page
 * finished loading still carries a precondition instead of drawing a 428.
 */
async function currentEtag<T>(
  queryClient: QueryClient,
  queryKey: readonly unknown[],
  path: string
): Promise<string | null> {
  const cached = await queryClient.ensureQueryData<Versioned<T>>({
    queryKey,
    queryFn: () => getVersioned<T>(path),
  });
  return cached.etag;
}

/**
 * Carry a write's response ETag into the cached read, so a second write issued before the
 * refetch lands already presents the new value rather than the one this write consumed.
 */
function adoptEtag(queryClient: QueryClient, queryKey: readonly unknown[], etag: string | null) {
  if (!etag) return;
  queryClient.setQueryData<Versioned<unknown>>(queryKey, (previous) =>
    previous ? { ...previous, etag } : previous
  );
}

/** On a stale precondition, reload the resource so the next attempt starts from the truth. */
function refetchOnStale(queryClient: QueryClient, queryKey: readonly unknown[], error: unknown) {
  if (preconditionFailure(error) === 'stale') {
    void queryClient.invalidateQueries({ queryKey });
  }
}

// Fields

export function useSchemaFieldsInfinite(
  options?: Pick<SchemaListOptions, 'pageSize' | 'search' | 'type' | 'sort'>
) {
  return useV2InfiniteList<SchemaField>(schemaFieldKeys, FIELDS_PATH, options);
}

/** One field, with the ETag its PATCH may present. */
export function useSchemaField(fieldId: string | undefined) {
  return useQuery({
    queryKey: schemaFieldKeys.detail(fieldId ?? ''),
    queryFn: () => getVersioned<SchemaField>(`${FIELDS_PATH}/${fieldId}`),
    select: (versioned: Versioned<SchemaField>) => versioned.record,
    enabled: Boolean(fieldId),
  });
}

export function useCreateSchemaField() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateFieldInput) => {
      const response = await api.post<ApiResponse<SchemaField>>(FIELDS_PATH, input);
      return response.data;
    },
    onSuccess: (created) => {
      logger.info('[Schema] Field created', { fieldId: created.fieldId, type: created.type });
      void queryClient.invalidateQueries({ queryKey: schemaFieldKeys.lists() });
    },
    onError: (error) => logger.error('[Schema] Field create failed', { error }),
  });
}

/**
 * PATCH a field. The route requires `If-Match`, so the write always presents the ETag of the
 * field's detail read, fetching the read first when it is not cached.
 */
export function useUpdateSchemaField() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ fieldId, ...input }: UpdateFieldInput & { fieldId: string }) => {
      const key = schemaFieldKeys.detail(fieldId);
      const etag = await currentEtag<SchemaField>(queryClient, key, `${FIELDS_PATH}/${fieldId}`);
      const result = await sendConditional<SchemaField>(
        'patch',
        `${FIELDS_PATH}/${fieldId}`,
        input,
        etag
      );
      adoptEtag(queryClient, key, result.etag);
      return result.record as SchemaField;
    },
    onSuccess: (updated) => {
      logger.info('[Schema] Field updated', { fieldId: updated.fieldId });
      void queryClient.invalidateQueries({ queryKey: schemaFieldKeys.all });
    },
    onError: (error, { fieldId }) => {
      logger.error('[Schema] Field update failed', { error });
      refetchOnStale(queryClient, schemaFieldKeys.detail(fieldId), error);
    },
  });
}

// Blocks

export function useSchemaBlocksInfinite(
  options?: Pick<SchemaListOptions, 'pageSize' | 'status' | 'search' | 'sort'> & {
    plane?: readonly BlockPlane[];
    scope?: readonly BlockScope[];
  }
) {
  return useV2InfiniteList<SchemaBlock>(schemaBlockKeys, BLOCKS_PATH, options);
}

/** One block, with the ETag its PATCH may present. `data` is the block itself. */
export function useSchemaBlock(blockId: string | undefined) {
  return useQuery({
    queryKey: schemaBlockKeys.detail(blockId ?? ''),
    queryFn: () => getVersioned<SchemaBlock>(`${BLOCKS_PATH}/${blockId}`),
    select: (versioned: Versioned<SchemaBlock>) => versioned.record,
    enabled: Boolean(blockId),
  });
}

export function useCreateSchemaBlock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateBlockInput) => {
      const response = await api.post<ApiResponse<SchemaBlock>>(BLOCKS_PATH, input);
      return response.data;
    },
    onSuccess: (created) => {
      logger.info('[Schema] Block created', {
        blockId: created.blockId,
        namespace: created.namespace,
      });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.lists() });
    },
    onError: (error) => logger.error('[Schema] Block create failed', { error }),
  });
}

/**
 * PATCH a block. Same required `If-Match` as a field: the write always presents the ETag of
 * the block's detail read, fetching the read first when it is not cached.
 */
export function useUpdateSchemaBlock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ blockId, ...input }: UpdateBlockInput & { blockId: string }) => {
      const key = schemaBlockKeys.detail(blockId);
      const etag = await currentEtag<SchemaBlock>(queryClient, key, `${BLOCKS_PATH}/${blockId}`);
      const result = await sendConditional<SchemaBlock>(
        'patch',
        `${BLOCKS_PATH}/${blockId}`,
        input,
        etag
      );
      adoptEtag(queryClient, key, result.etag);
      return result.record as SchemaBlock;
    },
    onSuccess: (updated) => {
      logger.info('[Schema] Block updated', { blockId: updated.blockId });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all });
    },
    onError: (error, { blockId }) => {
      logger.error('[Schema] Block update failed', { error });
      refetchOnStale(queryClient, schemaBlockKeys.detail(blockId), error);
    },
  });
}

// Block versions

/**
 * A block's published versions, ascending.
 *
 * Unpaged on purpose: a block has a handful of majors and the point of the list is to see
 * the whole lifecycle at once, so a "load more" would only hide the oldest.
 */
export function useBlockVersions(blockId: string | undefined) {
  return useQuery({
    queryKey: [...schemaBlockKeys.detail(blockId ?? ''), 'versions'],
    queryFn: async () => {
      const response = await api.get<ApiListResponse<BlockVersion>>(
        `${BLOCKS_PATH}/${blockId}/versions?pageSize=200`
      );
      return response.data.items;
    },
    enabled: Boolean(blockId),
  });
}

/** The query key of a block's draft read. Its cache holds the draft with its ETag. */
export function blockDraftKey(blockId: string) {
  return [...schemaBlockKeys.detail(blockId), 'draft'] as const;
}

/**
 * The block's one draft, or `null` when it has none (a `404` is an answer, not an error).
 *
 * Read with its `ETag`, which `PUT .../draft` must present: a lost update on a draft is
 * silent, because the second save discards the first one's fields.
 */
export function useBlockDraft(blockId: string | undefined) {
  return useQuery({
    queryKey: blockDraftKey(blockId ?? ''),
    queryFn: async (): Promise<Versioned<BlockVersion> | null> => {
      try {
        return await getVersioned<BlockVersion>(`${BLOCKS_PATH}/${blockId}/draft`);
      } catch (error) {
        if (isNotFound(error)) return null;
        throw error;
      }
    },
    select: (versioned: Versioned<BlockVersion> | null) => versioned?.record ?? null,
    enabled: Boolean(blockId),
  });
}

function isNotFound(error: unknown): boolean {
  return ApiError.isApiError(error) && error.status === 404;
}

/**
 * Create the block's draft from a set of field references.
 *
 * No number is chosen here: the server compares the draft with the live version of its base
 * major at publish and picks major, minor or patch. A block holds one draft at a time; a
 * second create is `409` `SCHEMA-021`.
 */
export function useCreateBlockDraft(blockId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input?: Partial<DraftContent> & { baseMajor?: number }) => {
      const response = await api.post<ApiResponse<BlockVersion>>(
        `${BLOCKS_PATH}/${blockId}/draft`,
        input ?? {}
      );
      return response.data;
    },
    onSuccess: (created) => {
      logger.info('[Schema] Draft created', { blockId, base: created.baseVersion });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all });
    },
    onError: (error) => logger.error('[Schema] Draft create failed', { blockId, error }),
  });
}

/** Drop the draft. */
export function useDropBlockDraft(blockId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      await api.delete(`${BLOCKS_PATH}/${blockId}/draft`);
    },
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all }),
    onError: (error) => logger.error('[Schema] Draft drop failed', { blockId, error }),
  });
}

/** What publishing the draft would do. Writes nothing; refuses what publish would refuse. */
export function usePreviewBlockDraft(blockId: string) {
  return useMutation({
    mutationFn: async () => {
      const response = await api.post<ApiResponse<PublishPlan>>(
        `${BLOCKS_PATH}/${blockId}/draft/preview`,
        {}
      );
      return response.data;
    },
  });
}

/**
 * Publish the draft. Answers **200** with the new version and the bump the server chose.
 *
 * A minor or patch supersedes the previous row of its major in the same transaction; a
 * major starts a new line and leaves the older ones live.
 */
export function usePublishBlockDraft(blockId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const response = await api.post<
        ApiResponse<Omit<PublishPlan, 'version'> & { version: BlockVersion }>
      >(`${BLOCKS_PATH}/${blockId}/draft/publish`, {});
      return response.data;
    },
    onSuccess: (published) => {
      logger.info('[Schema] Draft published', { blockId, version: published.version.version });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all });
    },
    onError: (error) => logger.error('[Schema] Draft publish failed', { blockId, error }),
  });
}

/** Deprecate or archive a major: both act on the major's live row. */
function useVersionLifecycleAction(action: 'deprecate' | 'archive', blockId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ major, confirm }: { major: number; confirm?: boolean }) => {
      const response = await api.post<ApiResponse<BlockVersion>>(
        `${BLOCKS_PATH}/${blockId}/versions/${major}/${action}`,
        confirm ? { confirm: true } : {}
      );
      return response.data;
    },
    onSuccess: (_result, { major }) => {
      logger.info(`[Schema] Major ${action}`, { blockId, major });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all });
    },
    onError: (error, { major }) =>
      logger.error(`[Schema] Major ${action} failed`, { blockId, major, error }),
  });
}

export function useDeprecateBlockVersion(blockId: string) {
  return useVersionLifecycleAction('deprecate', blockId);
}

/**
 * Archive a deprecated major.
 *
 * The block's last live major needs `confirm: true` (`409` `SCHEMA-073` without it): once it
 * is gone nothing resolves and writes to the namespace are refused.
 */
export function useArchiveBlockVersion(blockId: string) {
  return useVersionLifecycleAction('archive', blockId);
}

/**
 * Replace the draft's content. `If-Match` is required (428 without it, 412 when someone saved
 * in between); on a 412 the draft is re-read so the next save starts from it.
 */
export function useReplaceBlockDraft(blockId: string) {
  const queryClient = useQueryClient();
  const key = blockDraftKey(blockId);
  return useMutation({
    mutationFn: async (content: DraftContent) => {
      const cached = queryClient.getQueryData<Versioned<BlockVersion> | null>(key);
      const etag =
        cached?.etag ?? (await getVersioned<BlockVersion>(`${BLOCKS_PATH}/${blockId}/draft`)).etag;
      const result = await sendConditional<BlockVersion>(
        'put',
        `${BLOCKS_PATH}/${blockId}/draft`,
        content,
        etag
      );
      if (result.record) {
        queryClient.setQueryData<Versioned<BlockVersion>>(key, {
          record: result.record,
          etag: result.etag,
        });
      }
      return result.record as BlockVersion;
    },
    onSuccess: () => logger.info('[Schema] Draft saved', { blockId }),
    onError: (error) => {
      logger.error('[Schema] Draft save failed', { blockId, error });
      refetchOnStale(queryClient, key, error);
    },
  });
}

// Block settings (config)

export function blockConfigKey(blockId: string) {
  return [...schemaBlockKeys.detail(blockId), 'config'] as const;
}

/** The block's settings with the ETag every PATCH must present. */
export function useBlockConfig(blockId: string | undefined) {
  return useQuery({
    queryKey: blockConfigKey(blockId ?? ''),
    queryFn: () => getVersioned<BlockConfig>(`${BLOCKS_PATH}/${blockId}/config`),
    select: (versioned: Versioned<BlockConfig>) => versioned.record,
    enabled: Boolean(blockId),
  });
}

/**
 * PATCH the block's settings under `If-Match`. A 412 means someone else changed them: the
 * settings are re-read, and the caller says so rather than retrying the stale edit.
 */
export function useUpdateBlockConfig(blockId: string) {
  const queryClient = useQueryClient();
  const key = blockConfigKey(blockId);
  return useMutation({
    mutationFn: async (input: UpdateBlockConfigInput) => {
      const etag = await currentEtag<BlockConfig>(
        queryClient,
        key,
        `${BLOCKS_PATH}/${blockId}/config`
      );
      const result = await sendConditional<BlockConfig>(
        'patch',
        `${BLOCKS_PATH}/${blockId}/config`,
        input,
        etag
      );
      if (result.record) {
        queryClient.setQueryData<Versioned<BlockConfig>>(key, {
          record: result.record,
          etag: result.etag,
        });
      }
      return result.record as BlockConfig;
    },
    onSuccess: () => {
      logger.info('[Schema] Block settings updated', { blockId });
      void queryClient.invalidateQueries({
        queryKey: [...schemaBlockKeys.detail(blockId), 'index-state'],
      });
    },
    onError: (error) => {
      logger.error('[Schema] Block settings update failed', { blockId, error });
      refetchOnStale(queryClient, key, error);
    },
  });
}

// Impact, copy, delete

/** What depends on a block (or one major of it), from schema-owned data. */
export function useBlockImpact(blockId: string | undefined, major?: number, enabled = true) {
  return useQuery({
    queryKey: [...schemaBlockKeys.detail(blockId ?? ''), 'impact', major ?? null],
    queryFn: async () => {
      const query = major ? `?major=${major}` : '';
      const response = await api.get<ApiResponse<BlockImpact>>(
        `${BLOCKS_PATH}/${blockId}/impact${query}`
      );
      return response.data;
    },
    enabled: Boolean(blockId) && enabled,
  });
}

/**
 * Copy a block to a new namespace. A tenant block is marked superseded by the copy; a system
 * block is forked into the tenant and left untouched.
 */
export function useCopySchemaBlock(blockId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CopyBlockInput) => {
      const response = await api.post<ApiResponse<CopyBlockResult>>(
        `${BLOCKS_PATH}/${blockId}/copy`,
        input
      );
      return response.data;
    },
    onSuccess: (result) => {
      logger.info('[Schema] Block copied', { from: blockId, to: result.block.blockId });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all });
    },
    onError: (error) => logger.error('[Schema] Block copy failed', { blockId, error }),
  });
}

/** Delete a block that was never published (`schemas:delete`; `409 SCHEMA-075` otherwise). */
export function useDeleteSchemaBlock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (blockId: string) => {
      await api.delete(`${BLOCKS_PATH}/${blockId}`);
      return blockId;
    },
    onSuccess: (blockId) => {
      logger.info('[Schema] Block deleted', { blockId });
      queryClient.removeQueries({ queryKey: schemaBlockKeys.detail(blockId) });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.lists() });
    },
    onError: (error) => logger.error('[Schema] Block delete failed', { error }),
  });
}

/** Delete a field no published version uses (`schemas:delete`; `409 SCHEMA-075` otherwise). */
export function useDeleteSchemaField() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (fieldId: string) => {
      await api.delete(`${FIELDS_PATH}/${fieldId}`);
      return fieldId;
    },
    onSuccess: (fieldId) => {
      logger.info('[Schema] Field deleted', { fieldId });
      queryClient.removeQueries({ queryKey: schemaFieldKeys.detail(fieldId) });
      void queryClient.invalidateQueries({ queryKey: schemaFieldKeys.lists() });
    },
    onError: (error) => logger.error('[Schema] Field delete failed', { error }),
  });
}

/** Resolve a namespace to its block. A `404` is an answer: `null`. */
export function useSchemaBlockByNamespace(namespace: string | undefined) {
  return useQuery({
    queryKey: [...schemaBlockKeys.all, 'by-namespace', namespace ?? ''],
    queryFn: async () => {
      try {
        const response = await api.get<ApiResponse<SchemaBlock>>(
          `${BLOCKS_PATH}/by-namespace/${encodeURIComponent(namespace ?? '')}`
        );
        return response.data;
      } catch (error) {
        if (isNotFound(error)) return null;
        throw error;
      }
    },
    enabled: Boolean(namespace),
    staleTime: 60 * 1000,
  });
}

// Mappings and capabilities

/**
 * Every visible block's content-index mapping, all pages. A tenant has tens of blocks, not
 * thousands, so the pages are read through (at most 20 pages of 200) rather than offered as
 * "load more".
 */
export function useSchemaMappings(enabled = true) {
  return useQuery({
    queryKey: [...schemaBlockKeys.all, 'mappings'],
    queryFn: async () => {
      const items: ContentMappingItem[] = [];
      let cursor: string | undefined;
      for (let page = 0; page < 20; page += 1) {
        const params = new URLSearchParams({ pageSize: '200' });
        if (cursor) params.set('cursor', cursor);
        const response = await api.get<ApiListResponse<ContentMappingItem>>(
          `schemas/mappings?${params.toString()}`
        );
        items.push(...response.data.items);
        const next = response.data.pagination.nextCursor;
        if (!response.data.pagination.hasMore || !next) break;
        cursor = next;
      }
      return items;
    },
    enabled,
    staleTime: 30 * 1000,
  });
}

/** One block's flagged index paths and its partition's field budget. */
export function useBlockIndexState(blockId: string | undefined) {
  return useQuery({
    queryKey: [...schemaBlockKeys.detail(blockId ?? ''), 'index-state'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<BlockIndexState>>(
        `${BLOCKS_PATH}/${blockId}/index-state`
      );
      return response.data;
    },
    enabled: Boolean(blockId),
  });
}

/**
 * The reconcile state of the tenant's content index per family (`assets`, `entities`), read
 * from the indexes service's listing (`search:read`). A caller without that grant gets an
 * empty map, and the screen then says it cannot tell.
 */
export function useContentIndexStates(enabled = true) {
  return useQuery({
    queryKey: ['search-indexes', 'content-states'],
    queryFn: async () => {
      const response = await api.get<
        ApiListResponse<{ family?: string; state?: string; status?: string }>
      >('indexes/search-indexes?limit=10');
      const states: Record<string, string> = {};
      for (const index of response.data.items) {
        if (index.family && index.state) states[index.family] = index.state;
      }
      return states;
    },
    enabled,
    retry: false,
    staleTime: 30 * 1000,
  });
}

/**
 * Whether each flagged path of a block is in the tenant's index mapping yet, read from the
 * indexes service's reconcile record for the block's namespace (`search:read`) and joined with
 * the block's flagged paths. The query re-reads every few seconds while a field is pending and
 * stops once every field is settled. A caller without the grant, or a tenant whose index has no
 * record yet, gets no states and the screen says it cannot tell; nothing is polled then.
 */
export function useFieldIndexStates(block: BlockIndexState | undefined, enabled = true) {
  const family = block?.family ?? null;
  const namespace = block?.namespace ?? '';
  const query = useQuery({
    queryKey: ['search-indexes', 'content-paths', family, namespace, block?.revision],
    queryFn: async () => {
      const response = await api.get<ApiResponse<ContentPathReadiness>>(
        `indexes/content-indexes/${family}/paths?namespace=${encodeURIComponent(namespace)}`
      );
      return response.data;
    },
    enabled: enabled && Boolean(family) && Boolean(namespace),
    retry: false,
    staleTime: 0,
    refetchInterval: (q) =>
      block && anyPending(fieldIndexStates(block, q.state.data)) ? PENDING_REFETCH_MS : false,
  });
  const states: Record<string, FieldIndexState> | undefined = block
    ? fieldIndexStates(block, query.data)
    : undefined;
  return { states, isPolling: anyPending(states), isLoading: query.isLoading };
}

/** The tenant's capabilities document (`GET /schemas/capabilities`). */
export function useSchemaCapabilities(
  options: { effective?: boolean; mediaType?: string; purpose?: string } = {},
  enabled = true
) {
  return useQuery({
    queryKey: [...schemaBlockKeys.all, 'capabilities', options],
    queryFn: async () => {
      const params = new URLSearchParams();
      if (options.effective) params.set('effective', 'true');
      if (options.mediaType) params.set('mediaType', options.mediaType);
      if (options.purpose) params.set('purpose', options.purpose);
      const query = params.toString();
      const response = await api.get<ApiResponse<Record<string, unknown>>>(
        `schemas/capabilities${query ? `?${query}` : ''}`
      );
      return response.data;
    },
    enabled,
    staleTime: 60 * 1000,
  });
}
