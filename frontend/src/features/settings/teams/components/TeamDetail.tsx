/**
 * TeamDetail
 *
 * Team detail view with metadata, members list, and permission sets.
 * Edit/delete actions gated by useTeamPermissions().
 * Includes inline member add/remove and permission set management.
 */

import { TeamAgentToolsSection } from '@/features/agents/management/ManagementPages';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { useI18n } from '@/i18n';
import { Surface, Button, Chip, Spinner } from '@/shared/components/ui/primitives';
import { useTeamPermissions } from '@/authorization';
import { ArrowLeft, Pencil, Trash2 } from 'lucide-react';
import { PageHeader } from '@/shared/components/layout';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';
import { useTeam } from '../api';
import { TeamMembersList } from './TeamMembersList';
import { TeamAdminsPanel } from './TeamAdminsPanel';
import { TeamPermissionSets } from './TeamPermissionSets';
import type { Team } from '../types';

interface TeamDetailProps {
  teamId: string;
  onBack?: () => void;
  onEdit?: (team: Team) => void;
  onDelete?: (team: Team) => void;
}

export function TeamDetail({ teamId, onBack, onEdit, onDelete }: TeamDetailProps) {
  const { t } = useI18n(['settings', 'common']);
  const { canUpdate, canDelete } = useTeamPermissions();
  const { data: team, isLoading, error } = useTeam(teamId);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" />
      </div>
    );
  }

  if (error || !team) {
    return (
      <div className="text-center py-24">
        <p className="text-lg text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
        {onBack && (
          <Button variant="ghost" onPress={onBack} className="mt-4">
            <ArrowLeft className="w-4 h-4 mr-1.5" />
            {t('common:ACTIONS.BACK')}
          </Button>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* The `onPress` form of `back`, not a link: selecting a team is a state swap on
          the teams page, so there is no URL to navigate to. This view also OWNS the
          page h1 — the list header is unmounted while a team is selected. */}
      <PageHeader
        title={team.name}
        description={team.description || undefined}
        back={onBack ? { label: t('common:ACTIONS.BACK'), onPress: onBack } : undefined}
        badge={
          <Chip
            size="sm"
            className={
              team.status === 'active' ? 'bg-success/15 text-success' : 'bg-danger/15 text-danger'
            }
          >
            {team.status === 'active' ? t('common:STATUS.ACTIVE') : t('common:STATUS.DELETED')}
          </Chip>
        }
        actions={
          <>
            {canUpdate && onEdit && (
              <Button variant="ghost" size="sm" onPress={() => onEdit(team)}>
                <Pencil className="w-4 h-4 mr-1" />
                {t('TEAMS.EDIT_TEAM')}
              </Button>
            )}
            {canDelete && team.status === 'active' && onDelete && (
              <Button variant="danger" size="sm" onPress={() => onDelete(team)}>
                <Trash2 className="w-4 h-4 mr-1" />
                {t('TEAMS.DELETE_TEAM')}
              </Button>
            )}
          </>
        }
      />

      {/* Metadata */}
      <Surface variant="card">
        <Surface.Body>
          <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('TEAMS.COLUMNS.VISIBILITY')}
              </p>
              <Chip
                size="sm"
                className={
                  team.visibility === 'public'
                    ? 'bg-[var(--color-primary)]/15 text-[var(--color-primary)]'
                    : 'bg-warning/15 text-warning'
                }
              >
                {team.visibility === 'public'
                  ? t('TEAMS.VISIBILITY.PUBLIC')
                  : t('TEAMS.VISIBILITY.PRIVATE')}
              </Chip>
            </div>
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('TEAMS.COLUMNS.MEMBERS')}
              </p>
              <p className="text-sm font-medium text-[var(--color-text)]">{team.memberCount}</p>
            </div>
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('TEAMS.COLUMNS.CREATED')}
              </p>
              <p className="text-sm text-[var(--color-text)]">
                {team.createdAt ? formatDate(team.createdAt) : '—'}
              </p>
            </div>
            {team.department && (
              <div>
                <p className="text-xs text-[var(--color-text-secondary)]">
                  {t('common:LABELS.DEPARTMENT')}
                </p>
                <p className="text-sm text-[var(--color-text)]">{team.department}</p>
              </div>
            )}
          </div>
        </Surface.Body>
      </Surface>

      {/* Members */}
      <TeamMembersList teamId={teamId} memberCount={Number(team.memberCount) || 0} />

      {/* Per-team admins */}
      <TeamAdminsPanel teamId={teamId} />

      {/* Permission Sets */}
      <TeamPermissionSets teamId={teamId} />

      {/* The team's agent tools (its own boundary, so a failure stays here) */}
      <FeatureErrorBoundary feature="TeamAgentTools">
        <TeamAgentToolsSection teamId={teamId} isTeamAdmin={canUpdate} />
      </FeatureErrorBoundary>
    </div>
  );
}
