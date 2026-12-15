/**
 * The name to show for a collection type. Tenant types show the name their author typed; the
 * system `default` type is seeded with the English word "Default", so it is translated here.
 */
import type { CollectionType } from './types/collectionType';

type Translate = (key: string) => string;

export const SYSTEM_DEFAULT_TYPE_ID = 'default';

export function typeName(
  type: Pick<CollectionType, 'typeId' | 'name' | 'isSystem'>,
  t: Translate
): string {
  return type.isSystem && type.typeId === SYSTEM_DEFAULT_TYPE_ID
    ? t('collections:TYPES_ADMIN.SYSTEM_DEFAULT_NAME')
    : type.name;
}
