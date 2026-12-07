/**
 * TeamMembersList
 *
 * Flat member list (no role column) with add/remove actions.
 * Displays user name and email from denormalized member data.
 * Gates actions via useTeamPermissions().
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Surface, Button, Badge, Spinner } from '@/shared/components/ui/primitives';
import { useTeamPermissions } from '@/authorization';
import { Users, Plus, Trash2 } from 'lucide-react';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';
import { useTeamMembers, useRemoveTeamMember } from '../api';
import type { TeamMember } from '../types';
import { AddMemberDialog } from './AddMemberDialog';

interface TeamMembersListProps {
  teamId: string;
  memberCount?: number;
}

export function TeamMembersList({ teamId, memberCount = 0 }: TeamMembersListProps) {
  const { t } = useI18n(['settings', 'common']);
  const { canAddMember, canRemoveMember } = useTeamPermissions();
  const { data: membersData, isLoading } = useTeamMembers(teamId);
  const removeMember = useRemoveTeamMember(teamId);
  const [addDialogOpen, setAddDialogOpen] = useState(false);
  const [pendingRemovalUserId, setPendingRemovalUserId] = useState<string | null>(null);

  const members: TeamMember[] = membersData ?? [];

  const handleRemove = (userId: string) => {
    setPendingRemovalUserId(userId);
    removeMember.mutate(userId, {
      onSettled: () => setPendingRemovalUserId(null),
    });
  };

  return (
    <>
      <Surface variant="card">
        <Surface.Header>
          <div className="flex items-center justify-between w-full">
            <div className="flex items-center gap-2">
              <Users className="w-4 h-4 text-[var(--color-text-secondary)]" />
              <h2 className="text-sm font-medium text-[var(--color-text)]">
                {t('TEAMS.MEMBERS.TITLE')}
              </h2>
              <Badge variant="default">{memberCount}</Badge>
            </div>
            {canAddMember && (
              <Button variant="ghost" size="sm" onPress={() => setAddDialogOpen(true)}>
                <Plus className="w-4 h-4 mr-1" />
                {t('TEAMS.MEMBERS.ADD_MEMBER')}
              </Button>
            )}
          </div>
        </Surface.Header>
        <Surface.Body className="p-0">
          {isLoading ? (
            <div className="flex items-center justify-center py-8">
              <Spinner size="sm" />
            </div>
          ) : members.length === 0 ? (
            <div className="py-8 text-center">
              <p className="text-sm font-medium text-[var(--color-text)]">
                {t('TEAMS.MEMBERS.EMPTY_TITLE')}
              </p>
              <p className="text-xs text-[var(--color-text-secondary)] mt-1">
                {t('TEAMS.MEMBERS.EMPTY_DESC')}
              </p>
            </div>
          ) : (
            <div className="divide-y divide-[var(--color-border)]/50">
              {members.map((member: TeamMember) => {
                const fullName = [member.givenName, member.familyName].filter(Boolean).join(' ');
                // Primary line: real name → email → userId (never surface a raw UID
                // when we have an email). Subtitle repeats email only when the
                // primary line isn't already the email, to avoid duplication.
                const displayName = fullName || member.email || member.userId;
                // Only add an email subtitle when the primary line is a real name;
                // otherwise the primary line already IS the email (or, last resort,
                // the userId) and repeating an identifier below is noise.
                const subtitle = [
                  fullName ? member.email : '',
                  member.addedAt ? formatDate(member.addedAt) : '',
                ]
                  .filter(Boolean)
                  .join(' · ');
                return (
                  <div key={member.userId} className="flex items-center justify-between px-4 py-3">
                    <div className="flex flex-col">
                      <span className="text-sm font-medium text-[var(--color-text)]">
                        {displayName}
                      </span>
                      <span className="text-xs text-[var(--color-text-secondary)]">{subtitle}</span>
                    </div>
                    {canRemoveMember && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onPress={() => handleRemove(member.userId)}
                        isPending={pendingRemovalUserId === member.userId}
                      >
                        <Trash2 className="w-3.5 h-3.5 text-danger" />
                      </Button>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </Surface.Body>
      </Surface>

      <AddMemberDialog
        teamId={teamId}
        isOpen={addDialogOpen}
        onClose={() => setAddDialogOpen(false)}
      />
    </>
  );
}
