/**
 * TeamsPage
 *
 * Full team management page at /settings/teams.
 * List view with detail panel, create/edit/delete dialogs,
 * member management, and permission set assignment.
 *
 * Header matches the users page: title + loaded count, description, and the
 * create action on the page background, with the grid's own card starting below
 * it. The list used to sit inside a `Surface variant="panel"` whose header
 * doubled as the page heading, which put the page title inside the same box as
 * the table and gave this surface a different shape from every other settings
 * list.
 */

import { useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { motion } from 'framer-motion';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { useTeamPermissions } from '@/authorization';
import { Plus } from 'lucide-react';
import { TeamsList } from './components/TeamsList';
import { TeamDetail } from './components/TeamDetail';
import { CreateTeamDialog } from './components/CreateTeamDialog';
import { EditTeamDialog } from './components/EditTeamDialog';
import { DeleteTeamDialog } from './components/DeleteTeamDialog';
import type { Team } from './types';

export function TeamsPage() {
  const { t } = useI18n('settings');
  const { canCreate } = useTeamPermissions();

  const [selectedTeamId, setSelectedTeamId] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [editTeam, setEditTeam] = useState<Team | null>(null);
  const [deleteTeam, setDeleteTeam] = useState<Team | null>(null);
  // The list is cursor-paged, so only it knows how much has loaded.
  const [listState, setListState] = useState<{ loaded: number; hasMore: boolean }>({
    loaded: 0,
    hasMore: false,
  });

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="Teams" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            {/* List + header when no team selected */}
            {!selectedTeamId && (
              <>
                <PageHeader
                  title={t('TEAMS.TITLE')}
                  description={t('TEAMS.DESC')}
                  count={listState}
                  actions={
                    canCreate && (
                      <Button
                        variant="primary"
                        size="sm"
                        onPress={() => setCreateOpen(true)}
                        aria-label={t('TEAMS.CREATE_TEAM')}
                      >
                        <Plus className="w-4 h-4 mr-1" />
                        {t('TEAMS.CREATE_TEAM')}
                      </Button>
                    )
                  }
                />

                <TeamsList onSelectTeam={setSelectedTeamId} onLoadedChange={setListState} />
              </>
            )}

            {/* Detail view when a team is selected */}
            {selectedTeamId && (
              <TeamDetail
                teamId={selectedTeamId}
                onBack={() => setSelectedTeamId(null)}
                onEdit={(team) => setEditTeam(team)}
                onDelete={(team) => setDeleteTeam(team)}
              />
            )}
          </motion.div>

          {/* Dialogs */}
          <CreateTeamDialog isOpen={createOpen} onClose={() => setCreateOpen(false)} />

          {editTeam && (
            <EditTeamDialog isOpen={!!editTeam} onClose={() => setEditTeam(null)} team={editTeam} />
          )}

          {deleteTeam && (
            <DeleteTeamDialog
              isOpen={!!deleteTeam}
              onClose={() => {
                setDeleteTeam(null);
                setSelectedTeamId(null);
              }}
              team={deleteTeam}
            />
          )}
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
