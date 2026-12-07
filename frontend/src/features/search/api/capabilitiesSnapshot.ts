/**
 * Last-known search capabilities, persisted per tenant, user and profile.
 *
 * The search page cannot build its first request until the capabilities have
 * settled (they decide the rail pinning and the scope), so a cold deep link waits
 * one capabilities round trip (~0.5 s on dev) before the first search. The
 * snapshot seeds the query with the previous session's answer so the gate opens
 * immediately; react-query still refetches in the background once stale, and a
 * changed profile then re-keys the search exactly as before.
 *
 * Scoped by tenant and user so a sign-in as someone else, or a tenant switch,
 * never seeds another tenant's contract. Storage failures are non-fatal: no
 * snapshot simply means the previous behaviour.
 */
import { getAuthSession } from '@/features/auth/store/authStore';
import { logger } from '@/utils/logger';
import type { SearchCapabilities } from '../types';

const PREFIX = 'ml.search.capabilities.v1';

export interface CapabilitiesSnapshot {
  data: SearchCapabilities;
  updatedAt: number;
}

/** Null when there is no signed-in user with a tenant (nothing to scope by). */
export function capabilitiesSnapshotKey(profileId: string | undefined): string | null {
  const user = getAuthSession().user;
  const tenantId = user?.tenantId?.trim();
  if (!user?.id || !tenantId) return null;
  return `${PREFIX}:${tenantId}:${user.id}:${profileId ?? 'default'}`;
}

export function readCapabilitiesSnapshot(
  profileId: string | undefined
): CapabilitiesSnapshot | undefined {
  const key = capabilitiesSnapshotKey(profileId);
  if (!key) return undefined;
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return undefined;
    const parsed = JSON.parse(raw) as Partial<CapabilitiesSnapshot>;
    if (!parsed || typeof parsed !== 'object' || typeof parsed.updatedAt !== 'number') {
      return undefined;
    }
    if (!parsed.data || typeof parsed.data !== 'object') return undefined;
    return { data: parsed.data, updatedAt: parsed.updatedAt };
  } catch {
    logger.warn('[search] Failed to read the capabilities snapshot', { profileId });
    return undefined;
  }
}

export function writeCapabilitiesSnapshot(
  profileId: string | undefined,
  data: SearchCapabilities,
  now: number = Date.now()
): void {
  const key = capabilitiesSnapshotKey(profileId);
  if (!key) return;
  try {
    const snapshot: CapabilitiesSnapshot = { data, updatedAt: now };
    localStorage.setItem(key, JSON.stringify(snapshot));
  } catch {
    logger.warn('[search] Failed to persist the capabilities snapshot', { profileId });
  }
}
