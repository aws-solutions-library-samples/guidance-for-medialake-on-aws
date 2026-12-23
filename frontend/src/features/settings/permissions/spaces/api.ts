/**
 * Reads and writes for the Assign screen, over the existing permission routes
 * (`GET/POST /permissions`, `DELETE /permissions/<id>`). No new route.
 */
import { api, type ApiListResponse, type ApiResponse } from '@/shared/api';
import { isValidSpaceId } from '@/authorization/utils/spaceAccess';
import type { PermissionSet } from '../types';
import { pickSpaceSet, spaceEntryPermission, spaceSetName } from './spaceSet';

/** shortcut: 20 pages of 100 sets. A tenant with more sets than that is not expected. */
const MAX_PAGES = 20;

/**
 * Every active permission set. Follows the cursor: the server filters after it reads a page,
 * so a page can hold fewer sets than asked for while more remain.
 */
export async function fetchActiveSets(): Promise<PermissionSet[]> {
  const items: PermissionSet[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const params = new URLSearchParams({ pageSize: '100' });
    if (cursor) params.set('cursor', cursor);
    const response = await api.get<ApiListResponse<PermissionSet>>(
      `permissions?${params.toString()}`
    );
    items.push(...response.data.items);
    const { hasMore, nextCursor } = response.data.pagination;
    cursor = hasMore ? (nextCursor ?? undefined) : undefined;
    if (!cursor) break;
  }
  return items;
}

/** Two sets exist and the one that lost could not be archived. Carries both. */
export class SpaceSetDuplicateError extends Error {
  constructor(
    readonly winner: PermissionSet,
    readonly spare: PermissionSet
  ) {
    super(`a second access set exists: ${spare.name} (${spare.permissionSetId})`);
    this.name = 'SpaceSetDuplicateError';
  }
}

/** The Space's set was archived before the assignment and no live one exists. */
export class SpaceSetArchivedError extends Error {
  constructor(readonly spaceId: string) {
    super(`the access set for ${spaceId} is archived`);
    this.name = 'SpaceSetArchivedError';
  }
}

const inFlight = new Map<string, Promise<PermissionSet>>();

async function findOrCreate(spaceId: string): Promise<PermissionSet> {
  const existing = pickSpaceSet(await fetchActiveSets(), spaceId);
  if (existing) return existing;

  let created: PermissionSet;
  try {
    const response = await api.post<ApiResponse<PermissionSet>>('permissions', {
      name: spaceSetName(spaceId),
      description: `Opens the ${spaceId} Space and grants nothing else.`,
      permissions: { [spaceEntryPermission(spaceId)]: true },
    });
    created = response.data;
  } catch (error) {
    // Another administrator may have created it between our read and our write.
    const raced = pickSpaceSet(await fetchActiveSets(), spaceId);
    if (raced) return raced;
    throw error;
  }

  // The server checks the name with a read before it writes, so two creates can both succeed.
  // Every browser picks the earliest set; the one that is not it archives its own.
  const winner = pickSpaceSet(await fetchActiveSets(), spaceId);
  if (winner && winner.permissionSetId !== created.permissionSetId) {
    try {
      await api.delete(`permissions/${created.permissionSetId}`);
    } catch {
      throw new SpaceSetDuplicateError(winner, created);
    }
    return winner;
  }
  return created;
}

/**
 * The set that grants only `spaces.<id>:open`: found, or created once. Two calls for the same
 * Space in one browser share one request.
 */
export function ensureSpaceSet(spaceId: string): Promise<PermissionSet> {
  if (!isValidSpaceId(spaceId)) return Promise.reject(new Error(`"${spaceId}" is not a Space id`));
  const running = inFlight.get(spaceId);
  if (running) return running;
  const promise = findOrCreate(spaceId).finally(() => inFlight.delete(spaceId));
  inFlight.set(spaceId, promise);
  return promise;
}

/**
 * The set to assign to, settled just before the assignment. The first assignment of a Space
 * creates its set (and settles a race); a view of the screen writes nothing. The set's status
 * is read once more, because the list can be a few seconds old and the server accepts an
 * assignment to an archived set without effect. `spare` is a second set that could not be
 * archived, for the screen to name.
 */
export async function prepareAssign(
  spaceId: string
): Promise<{ set: PermissionSet; spare: PermissionSet | null }> {
  let set: PermissionSet;
  let spare: PermissionSet | null = null;
  try {
    set = await ensureSpaceSet(spaceId);
  } catch (error) {
    if (!(error instanceof SpaceSetDuplicateError)) throw error;
    set = error.winner;
    spare = error.spare;
  }
  const fresh = await api.get<ApiResponse<PermissionSet>>(`permissions/${set.permissionSetId}`);
  if (fresh.data.status !== 'active') {
    const live = pickSpaceSet(await fetchActiveSets(), spaceId);
    if (!live) throw new SpaceSetArchivedError(spaceId);
    set = live;
  }
  return { set, spare };
}
