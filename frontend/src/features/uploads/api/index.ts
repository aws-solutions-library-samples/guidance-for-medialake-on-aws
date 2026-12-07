/**
 * Uploads feature API — targets + location memory.
 *
 * All calls ride the shared authenticated `api` client and the standard
 * `{ data, meta }` envelope. Targets are filtered server-side by each target's
 * access mode (open / restricted to its grants / closed), the same rules the
 * edge authorizer evaluates, so what this lists is exactly what the caller may
 * upload to.
 */

import { api } from '@/shared/api';
import type { UploadAccess, UploadAccessMode, UploadLocation, UploadTarget } from '../config/types';

interface Envelope<T> {
  data: T;
}

/** Targets (connectors + aliases) the caller may upload to. */
export async function listUploadTargets(): Promise<UploadTarget[]> {
  const { data } = await api.get<Envelope<{ targets: UploadTarget[] }>>('uploads/targets');
  return data.targets ?? [];
}

/** The caller's location memory: recents (top 3) + favorites. */
export async function listUploadLocations(): Promise<{
  recent: UploadLocation[];
  favorites: UploadLocation[];
}> {
  const { data } =
    await api.get<Envelope<{ recent: UploadLocation[]; favorites: UploadLocation[] }>>(
      'uploads/locations'
    );
  return { recent: data.recent ?? [], favorites: data.favorites ?? [] };
}

export async function addFavoriteLocation(location: UploadLocation): Promise<void> {
  await api.post('uploads/locations/favorites', {
    targetType: location.targetType,
    targetId: location.targetId,
    folder: location.folder,
    displayName: location.displayName,
  });
}

export async function removeFavoriteLocation(location: UploadLocation): Promise<void> {
  await api.delete('uploads/locations/favorites', {
    targetType: location.targetType,
    targetId: location.targetId,
    folder: location.folder,
  });
}

/**
 * The control-plane presign path for a destination. The managed library is the
 * plain `/uploads/presigned-url`; connector/alias targets use their declared
 * routes (edge-authorized as the Connector/UploadAlias Cedar resource with the
 * 'upload' action).
 */
export function presignPathFor(target?: UploadTarget): string {
  if (!target) return 'uploads/presigned-url';
  return target.type === 'connector'
    ? `uploads/connectors/${target.id}/presigned-url`
    : `uploads/aliases/${target.id}/presigned-url`;
}

/** A target's access mode and allow-lists (needs `uploads.aliases:manage`). */
export async function getUploadAccess(
  target: Pick<UploadTarget, 'type' | 'id'>
): Promise<UploadAccess> {
  const { data } = await api.get<Envelope<UploadAccess>>(
    `uploads/targets/${target.type}/${encodeURIComponent(target.id)}/access`
  );
  return data;
}

/** Set a target's access mode: open (default), restricted to its grants, or closed. */
export async function setUploadAccess(
  target: Pick<UploadTarget, 'type' | 'id'>,
  mode: UploadAccessMode
): Promise<void> {
  await api.put(`uploads/targets/${target.type}/${encodeURIComponent(target.id)}/access`, {
    mode,
  });
}

/** An upload alias (a fixed destination inside a connector). */
export interface UploadAlias {
  aliasId: string;
  displayName: string;
  connectorId: string;
  destinationPrefix: string;
}

/** Every alias in the tenant (needs `uploads.aliases:list`). */
export async function listUploadAliases(): Promise<UploadAlias[]> {
  const { data } = await api.get<Envelope<{ aliases: UploadAlias[] }>>('uploads/aliases');
  return data.aliases ?? [];
}
