/**
 * inFlightWork — a registry of work that must settle before the auth context
 * changes underneath it.
 *
 * Motivating case: a tenant switch force-refreshes the JWT, after which the
 * backend resolves a DIFFERENT tenant. Upload sessions are tenant-partitioned
 * (`TENANT#{t}#UPLOAD#{id}`), so completing a session created under the previous
 * tenant would look up a key that does not exist — the object would sit in S3
 * having never been registered, with no asset and no pipeline run. Completing it
 * under the new tenant is NOT an option: that would write across a tenant
 * boundary.
 *
 * So the only correct moment to finish that work is BEFORE the token changes.
 * Features register a drain callback; the tenant switch awaits them, bounded, and
 * proceeds regardless so a stuck upload can never trap the user in a workspace.
 *
 * Deliberately a module-level controller (same shape as `confirmController`) so
 * unrelated features stay decoupled — the auth/tenant code does not import from
 * the uploads feature.
 */

import { logger } from '@/utils/logger';

/** Resolves once the registrant has no work left that would be lost. */
type DrainFn = () => Promise<void>;

const drains = new Set<DrainFn>();

/** Register a drain callback. Returns an unregister function for cleanup. */
export function registerInFlightWork(drain: DrainFn): () => void {
  drains.add(drain);
  return () => {
    drains.delete(drain);
  };
}

/**
 * Tenant changes, for work that must never be sent under the next tenant's token (the Agents
 * tab layout). The tenant switch calls `beginTenantChange(tenantId)` before it drains, with the
 * tenant the session carries then, and `noteSessionTenant` on each session change while it
 * runs. A change counts the moment the session first carries another tenant: in the same store
 * update that remounts the tenant-keyed frame, so a view mounted for the new tenant already sees
 * the new count, whenever it mounts. Each begin returns its own end function, so overlapping
 * switches each end their own mark. While a switch runs, and after a change, work made before
 * it is not sent. A switch that ends without changing the tenant changes nothing.
 */
let tenantChanges = 0;
let changing = 0;
let seenTenant: string | null = null;

export function beginTenantChange(tenantId: string | null | undefined): () => void {
  // With no switch running, the tenant now is where this one starts from (a sign-in since the
  // last switch may have changed it); it counts nothing by itself.
  if (changing === 0) seenTenant = tenantId || null;
  changing += 1;
  let ended = false;
  return () => {
    if (ended) return;
    ended = true;
    changing -= 1;
  };
}

/** The tenant the session carries now. A new one while a switch runs is one change. */
export function noteSessionTenant(tenantId: string | null | undefined): void {
  // No tenant (signed out, or a failed refresh that ended the session) changes nothing here.
  if (changing === 0 || !tenantId || tenantId === seenTenant) return;
  if (seenTenant !== null) tenantChanges += 1;
  seenTenant = tenantId;
}

/** How many tenant changes completed, and whether one is running now. */
export function tenantChangeState(): { completed: number; running: boolean } {
  return { completed: tenantChanges, running: changing > 0 };
}

/** True when any registrant currently reports work in flight. */
export function hasInFlightWork(): boolean {
  return drains.size > 0;
}

/**
 * Wait for all registered work to settle, bounded by `timeoutMs`.
 *
 * @returns `true` if everything drained, `false` on timeout (caller should warn
 * the user that some work may not have finished). Never rejects: a failing drain
 * must not block the caller's own flow.
 */
export async function drainInFlightWork(timeoutMs = 30_000): Promise<boolean> {
  if (drains.size === 0) return true;

  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<false>((resolve) => {
    timer = setTimeout(() => resolve(false), timeoutMs);
  });

  try {
    const all = Promise.allSettled([...drains].map((d) => d())).then(() => true as const);
    const drained = await Promise.race([all, timeout]);
    if (!drained) {
      logger.warn('[inFlightWork] Timed out waiting for in-flight work to settle');
    }
    return drained;
  } finally {
    if (timer) clearTimeout(timer);
  }
}
