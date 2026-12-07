/**
 * A metadata namespace's name as a person knows it.
 *
 * An entity type's namespace is its schema id (`sch-system-entity-location`, `blk-…`), which
 * means nothing to a reader. The type catalog knows which type owns each schema id, so its
 * display name is the label; anything else is humanized (`editorial.interviews` →
 * `Interviews`). A raw id is never shown as the label.
 */

import { useCallback, useMemo } from 'react';
import { useI18n } from '@/i18n';
import { useEntityTypes } from '../../api';
import { humanizeNamespace, type NamespaceLabeler } from '../../model/activityModel';

export function useNamespaceLabel(): NamespaceLabeler {
  const { t } = useI18n('entities');
  const { data: types } = useEntityTypes();
  const byNamespace = useMemo(() => {
    const map = new Map<string, string>();
    for (const type of types ?? []) {
      if (type.sourceSchemaId && type.displayName) map.set(type.sourceSchemaId, type.displayName);
    }
    return map;
  }, [types]);
  return useCallback(
    (namespace: string) =>
      byNamespace.get(namespace) ??
      (humanizeNamespace(namespace) || t('ACTIVITY.NAMESPACE_UNNAMED')),
    [byNamespace, t]
  );
}
