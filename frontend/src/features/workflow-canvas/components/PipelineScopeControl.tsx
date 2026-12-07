/**
 * PipelineScopeControl — Team-scope selector for a pipeline.
 *
 * Offers "Tenant (default)" or "Team" + a team picker. Selecting a team makes
 * the pipeline team-scoped: grants on it are effective only for members of the
 * owning team. Selecting Tenant clears scope (sent as an explicit `null` on
 * update so the backend distinguishes "clear" from "unchanged").
 *
 * The picker lists the teams visible to the caller via `useTeams`. Actual
 * membership enforcement is server-side: the backend rejects a team the caller
 * isn't a member of (400 PIPE_TEAM_001/002), surfaced by the save error path.
 */

import { useMemo } from 'react';
import { Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useTeams } from '@/features/settings/teams/api';

// Types

export interface PipelineScopeControlProps {
  /** Current scope: a team id for team scope, or null/undefined for tenant. */
  teamId: string | null | undefined;
  /** Called with a team id (team scope) or null (tenant scope). */
  onChange: (teamId: string | null) => void;
  className?: string;
}

const TENANT_KEY = '__TENANT__';

// Component

export function PipelineScopeControl({ teamId, onChange, className }: PipelineScopeControlProps) {
  const { t } = useI18n(['workflows', 'common']);
  const { data: teams } = useTeams();

  const teamItems = useMemo(
    () =>
      (Array.isArray(teams) ? teams : [])
        .filter((team) => team.status === 'active')
        .map((team) => ({ id: team.teamId, name: team.name })),
    [teams]
  );

  const scopeItems = useMemo(
    () => [
      { id: TENANT_KEY, labelKey: 'PIPELINES.SCOPE.TENANT' },
      { id: 'team', labelKey: 'PIPELINES.SCOPE.TEAM' },
    ],
    []
  );

  const isTeamScope = teamId != null && teamId !== '';

  return (
    <div className={className}>
      <div className="flex flex-col gap-3">
        <Select
          label={t('PIPELINES.SCOPE.LABEL')}
          selectedKey={isTeamScope ? 'team' : TENANT_KEY}
          onSelectionChange={(key) => {
            if (key === TENANT_KEY) {
              onChange(null);
            } else if (!isTeamScope) {
              // Switching to team scope: preselect the first visible team so
              // the payload is never "team scope without a team".
              onChange(teamItems[0]?.id ?? null);
            }
          }}
          items={scopeItems}
        >
          {(item) => <SelectItem id={item.id}>{t(item.labelKey)}</SelectItem>}
        </Select>

        {isTeamScope &&
          (teamItems.length > 0 ? (
            <Select
              label={t('PIPELINES.SCOPE.TEAM_PICKER_LABEL')}
              placeholder={t('PIPELINES.SCOPE.TEAM_PICKER_PLACEHOLDER')}
              selectedKey={teamId ?? null}
              onSelectionChange={(key) => onChange(key)}
              items={
                // Keep the current (possibly not-listed) team selectable so an
                // existing scope renders even when the team list omits it.
                teamItems.some((item) => item.id === teamId)
                  ? teamItems
                  : [{ id: teamId as string, name: teamId as string }, ...teamItems]
              }
            >
              {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
            </Select>
          ) : (
            <p className="text-sm text-text-secondary">{t('PIPELINES.SCOPE.NO_TEAMS')}</p>
          ))}

        {/* Blast-radius helper: setting team scope silently de-activates
            grants held by non-members. */}
        <p className="text-xs text-text-secondary">{t('PIPELINES.SCOPE.BLAST_RADIUS_NOTE')}</p>
      </div>
    </div>
  );
}

export default PipelineScopeControl;
