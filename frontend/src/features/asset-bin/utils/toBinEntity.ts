/**
 * Mapper from the entities feature's Entity model onto a bin item.
 *
 * An entity in the bin is an `entity` platform reference keyed `ENTITY#{id}`, so it is
 * never confused with an asset that happens to share the id (`ASSET#{id}`).
 */

import type { Entity } from '@/features/entities/types';
import type { BinItemInput } from '../types';

/** Map a loaded Entity (browse rows) onto a bin item. */
export function entityToBinItem(entity: Entity): BinItemInput {
  return {
    ref: { kind: 'entity', entityId: entity.id },
    display: {
      name: entity.name,
      // Entities have no asset type; the bin renders them by `entityType`.
      type: 'other',
      entityType: entity.entityTypeId,
      ...(entity.thumbnail ? { thumbnail: entity.thumbnail } : {}),
    },
  };
}
