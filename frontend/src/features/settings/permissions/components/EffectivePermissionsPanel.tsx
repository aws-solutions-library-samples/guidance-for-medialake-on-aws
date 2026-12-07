/**
 * EffectivePermissionsPanel
 *
 * Surface card showing grouped effective permissions with count badge.
 */

import { useMemo } from 'react';
import { Surface, Badge, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useEffectivePermissions } from '../hooks/useTeamHooks';
import { parsePermissionString } from '../utils/permissionStringUtils';

interface EffectivePermissionsPanelProps {
  permissionSetId: string;
}

export function EffectivePermissionsPanel({ permissionSetId }: EffectivePermissionsPanelProps) {
  const { t } = useI18n(['permissions', 'common']);
  const { data: effective, isLoading } = useEffectivePermissions(permissionSetId);

  const grouped = useMemo(() => {
    if (!effective) return {};
    const groups: Record<string, string[]> = {};
    // `effective` is a LIST of granted permission strings (e.g. "assets:read").
    for (const perm of effective) {
      const parsed = parsePermissionString(perm);
      if (!parsed) continue;
      if (!groups[parsed.resource]) {
        groups[parsed.resource] = [];
      }
      groups[parsed.resource].push(parsed.action);
    }
    return groups;
  }, [effective]);

  const totalCount = useMemo(
    () => Object.values(grouped).reduce((sum, actions) => sum + actions.length, 0),
    [grouped]
  );

  return (
    <Surface variant="card" className="p-4">
      <div className="flex items-center justify-between mb-3">
        <h3 className="text-sm font-medium text-[var(--color-text)]">{t('EFFECTIVE.TITLE')}</h3>
        <Badge variant="default">{totalCount}</Badge>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-4">
          <Spinner size="sm" />
        </div>
      ) : Object.keys(grouped).length === 0 ? (
        <p className="text-xs text-[var(--color-text-secondary)] py-2">
          {t('EFFECTIVE.NO_PERMISSIONS')}
        </p>
      ) : (
        <div className="space-y-3">
          {Object.entries(grouped)
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([resource, actions]) => (
              <div key={resource}>
                <div className="flex items-center justify-between">
                  <span className="text-xs font-medium text-[var(--color-text)]">{resource}</span>
                  <Badge variant="default" className="text-[10px]">
                    {actions.length}
                  </Badge>
                </div>
                <div className="flex flex-wrap gap-1 mt-1">
                  {[...actions].sort().map((action) => (
                    <span
                      key={action}
                      className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-primary)]/10 text-[var(--color-primary)]"
                    >
                      {action}
                    </span>
                  ))}
                </div>
              </div>
            ))}
        </div>
      )}
    </Surface>
  );
}
