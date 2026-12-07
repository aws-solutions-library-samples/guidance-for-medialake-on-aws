/**
 * DeleteTeamDialog
 *
 * Confirmation dialog for soft-deleting a team.
 * Gated by useTeamPermissions().canDelete.
 */

import { Button, Dialog } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useTeamPermissions } from '@/authorization';
import { useDeleteTeam } from '../api';
import { AlertTriangle } from 'lucide-react';
import type { Team } from '../types';

interface DeleteTeamDialogProps {
  isOpen: boolean;
  onClose: () => void;
  team: Team;
}

export function DeleteTeamDialog({ isOpen, onClose, team }: DeleteTeamDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const { canDelete } = useTeamPermissions();
  const deleteTeam = useDeleteTeam();

  if (!canDelete) return null;

  const handleConfirm = () => {
    deleteTeam.mutate(team.teamId, {
      onSuccess: () => {
        onClose();
      },
    });
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="sm">
      <div className="flex items-center gap-2 mb-4">
        <AlertTriangle className="w-5 h-5 text-danger" />
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('TEAMS.DELETE_TITLE')}
        </h2>
      </div>

      <div className="space-y-3">
        <p className="text-[var(--color-text-secondary)]">{t('TEAMS.DELETE_CONFIRM')}</p>
        <p className="text-sm font-semibold text-[var(--color-text)]">{team.name}</p>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={deleteTeam.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={handleConfirm} isPending={deleteTeam.isPending}>
          {t('TEAMS.DELETE_TEAM')}
        </Button>
      </div>
    </Dialog>
  );
}
