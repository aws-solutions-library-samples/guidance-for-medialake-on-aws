/**
 * Schema Service API hooks — fields, blocks, block majors, profiles and mounts.
 *
 * **Hand-rolled rather than `createResourceHooks`**, for the same reason the users-admin
 * list is: the factory constrains its entity to `BaseEntity`, which requires `tenantId`,
 * `createdAt` and `updatedAt`. A `Field` returns none of those (ownership is
 * `ownerTenantId`, and a field carries no timestamps), and a `Profile` returns none either.
 * Declaring them anyway to satisfy the constraint would put three keys in the type that the
 * API never sends — a lie the compiler would then help propagate.
 *
 * Two of the five resources are not collections at all:
 *
 * * **Block majors** are addressed under their block and their lifecycle is four verbs, not
 *   a PATCH. Publishing answers **200** with the active major; the indexes service then
 *   maps it into every tenant's content index.
 * * **Mounts** are addressed under their profile and come back INLINE on the profile detail
 *   read, so listing them needs no request of its own.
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

import type {
  BlockPlane,
  BlockScope,
  BlockVersion,
  CreateBlockInput,
  CreateFieldInput,
  CreateMountInput,
  CreateProfileInput,
  SchemaAxis,
  SchemaBlock,
  SchemaField,
  SchemaMount,
  SchemaProfile,
  SchemaFilters,
  UpdateBlockInput,
  UpdateFieldInput,
  UpdateProfileInput,
} from '../types';

const FIELDS_PATH = 'schemas/fields';
const BLOCKS_PATH = 'schemas/blocks';
const PROFILES_PATH = 'schemas/profiles';
const AXES_PATH = 'schemas/axes';

/** Server caps at 200; 50 is what the grid loads per page. */
export const SCHEMA_PAGE_SIZE = 50;

export const schemaFieldKeys = createQueryKeys<SchemaFilters>('schema-fields');
export const schemaBlockKeys = createQueryKeys<SchemaFilters>('schema-blocks');
export const schemaProfileKeys = createQueryKeys<SchemaFilters>('schema-profiles');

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

/** A conditional write. `If-Match` is sent whenever an ETag is known. */
async function sendConditional<T>(
  method: 'post' | 'patch' | 'delete',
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
 * PATCH a field. `If-Match` is optional on this route and enforced when present, so it is
 * sent whenever the field's detail read is cached; a field edited without having been read
 * is still accepted, unconditionally.
 */
export function useUpdateSchemaField() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ fieldId, ...input }: UpdateFieldInput & { fieldId: string }) => {
      const key = schemaFieldKeys.detail(fieldId);
      const etag = queryClient.getQueryData<Versioned<SchemaField>>(key)?.etag ?? null;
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
 * PATCH a block. Same optional-but-enforced `If-Match` as a field: sent whenever the block's
 * detail read is cached (the block detail page always has it).
 */
export function useUpdateSchemaBlock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ blockId, ...input }: UpdateBlockInput & { blockId: string }) => {
      const key = schemaBlockKeys.detail(blockId);
      const etag = queryClient.getQueryData<Versioned<SchemaBlock>>(key)?.etag ?? null;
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

// Block majors

/**
 * A block's majors, ascending.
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

/**
 * Create a DRAFT major from a set of field references.
 *
 * The major number is derived server-side (`latestMajor + 1`) and deliberately not accepted
 * from the caller: two drafts claiming one number would surface as a mount resolving to the
 * wrong field set.
 */
export function useCreateBlockVersion(blockId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      fields: Array<{
        fieldId: string;
        name: string;
        required?: boolean;
        tightenings?: Record<string, unknown>;
      }>;
      granularityPolicy?: Record<string, unknown>;
    }) => {
      const response = await api.post<ApiResponse<BlockVersion>>(
        `${BLOCKS_PATH}/${blockId}/versions`,
        input
      );
      return response.data;
    },
    onSuccess: (created) => {
      logger.info('[Schema] Draft major created', { blockId, major: created.major });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all });
    },
    onError: (error) => logger.error('[Schema] Draft major create failed', { blockId, error }),
  });
}

/** One shared shape for the three lifecycle verbs — they differ only in the path segment. */
function useVersionLifecycleAction(action: 'publish' | 'deprecate' | 'archive', blockId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (major: number) => {
      const response = await api.post<ApiResponse<BlockVersion>>(
        `${BLOCKS_PATH}/${blockId}/versions/${major}/${action}`,
        {}
      );
      return response.data;
    },
    onSuccess: (_result, major) => {
      logger.info(`[Schema] Major ${action}`, { blockId, major });
      void queryClient.invalidateQueries({ queryKey: schemaBlockKeys.all });
    },
    onError: (error, major) =>
      logger.error(`[Schema] Major ${action} failed`, { blockId, major, error }),
  });
}

/**
 * Publish a draft. Answers **200** with the active major.
 *
 * At that moment the field references freeze, the resolved snapshot is written and the
 * content hash is computed, in one transaction with the publish event. Per-tenant search
 * mapping state is reported by the rollout read.
 */
export function usePublishBlockVersion(blockId: string) {
  return useVersionLifecycleAction('publish', blockId);
}

export function useDeprecateBlockVersion(blockId: string) {
  return useVersionLifecycleAction('deprecate', blockId);
}

/**
 * Archive a deprecated major.
 *
 * Refused while any mount still pins it (`SCHEMA-049`), and the refusal names the mounts —
 * archiving out from under a live mount leaves instances validating against a major that
 * can no longer be resolved.
 */
export function useArchiveBlockVersion(blockId: string) {
  return useVersionLifecycleAction('archive', blockId);
}

// Axes

/** Axes are few; one page is the whole set for any realistic tenant. */
export function useSchemaAxes() {
  return useQuery({
    queryKey: ['schema-axes', 'list'] as const,
    queryFn: async () => {
      const response = await api.get<ApiListResponse<SchemaAxis>>(`${AXES_PATH}?pageSize=200`);
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
  });
}

// Profiles

export function useSchemaProfilesInfinite(
  options?: Pick<SchemaListOptions, 'pageSize' | 'search' | 'sort'>
) {
  return useV2InfiniteList<SchemaProfile>(schemaProfileKeys, PROFILES_PATH, options);
}

/**
 * One profile and its mounts. `data` is the profile; the ETag it was served with stays in
 * the cache, and is what every profile and mount write below presents as `If-Match`.
 */
export function useSchemaProfile(profileId: string | undefined) {
  return useQuery({
    queryKey: schemaProfileKeys.detail(profileId ?? ''),
    queryFn: () => getVersioned<SchemaProfile>(`${PROFILES_PATH}/${profileId}`),
    select: (versioned: Versioned<SchemaProfile>) => versioned.record,
    enabled: Boolean(profileId),
  });
}

export function useCreateSchemaProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateProfileInput) => {
      const response = await api.post<ApiResponse<SchemaProfile>>(PROFILES_PATH, input);
      return response.data;
    },
    onSuccess: (created) => {
      logger.info('[Schema] Profile created', { profileId: created.profileId });
      void queryClient.invalidateQueries({ queryKey: schemaProfileKeys.lists() });
    },
    onError: (error) => logger.error('[Schema] Profile create failed', { error }),
  });
}

/**
 * The shared shape of every write against one profile — the profile PATCH and the mount
 * create/delete. All three REQUIRE `If-Match` (428 without, 412 when stale), all three are
 * checked against the same profile ETag, and each answers with the profile's NEW ETag.
 */
function useProfileWrite<TInput, TResult>(
  profileId: string,
  label: string,
  request: (input: TInput) => { method: 'post' | 'patch' | 'delete'; path: string; json?: unknown },
  toResult: (record: unknown, input: TInput) => TResult
) {
  const queryClient = useQueryClient();
  const key = schemaProfileKeys.detail(profileId);
  return useMutation({
    mutationFn: async (input: TInput) => {
      const etag = await currentEtag<SchemaProfile>(
        queryClient,
        key,
        `${PROFILES_PATH}/${profileId}`
      );
      const { method, path, json } = request(input);
      const result = await sendConditional<unknown>(method, path, json, etag);
      adoptEtag(queryClient, key, result.etag);
      return toResult(result.record, input);
    },
    onSuccess: () => {
      logger.info(`[Schema] ${label}`, { profileId });
      void queryClient.invalidateQueries({ queryKey: schemaProfileKeys.all });
    },
    onError: (error) => {
      logger.error(`[Schema] ${label} failed`, { profileId, error });
      refetchOnStale(queryClient, key, error);
    },
  });
}

export function useUpdateSchemaProfile(profileId: string) {
  return useProfileWrite<UpdateProfileInput, SchemaProfile>(
    profileId,
    'Profile updated',
    (input) => ({ method: 'patch', path: `${PROFILES_PATH}/${profileId}`, json: input }),
    (record) => record as SchemaProfile
  );
}

// Mounts — addressed under a profile, never on their own

export function useCreateMount(profileId: string) {
  return useProfileWrite<CreateMountInput, SchemaMount>(
    profileId,
    'Mount created',
    (input) => ({ method: 'post', path: `${PROFILES_PATH}/${profileId}/mounts`, json: input }),
    (record) => record as SchemaMount
  );
}

export function useDeleteMount(profileId: string) {
  return useProfileWrite<string, string>(
    profileId,
    'Mount removed',
    (mountId) => ({ method: 'delete', path: `${PROFILES_PATH}/${profileId}/mounts/${mountId}` }),
    (_record, mountId) => mountId
  );
}
