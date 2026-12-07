/**
 * AddMemberDialog
 *
 * Dialog for adding a member to a team by selecting from available users.
 * Uses a dropdown populated from the Users Service instead of a text input.
 */

import { useState } from 'react';
import { Button, Dialog, Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useAddTeamMember, useAvailableUsers, useTeamMembers } from '../api';

interface AddMemberDialogProps {
  teamId: string;
  isOpen: boolean;
  onClose: () => void;
}

export function AddMemberDialog({ teamId, isOpen, onClose }: AddMemberDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const addMember = useAddTeamMember(teamId);
  const { data: availableUsers, isLoading: usersLoading } = useAvailableUsers();
  const { data: currentMembers } = useTeamMembers(teamId);
  const [selectedUserId, setSelectedUserId] = useState<string>('');

  // Filter out users already in the team
  const memberIds = new Set((currentMembers ?? []).map((m) => m.userId));
  const filteredUsers = (availableUsers ?? []).filter((u) => !memberIds.has(u.userId));

  const selectedUser = filteredUsers.find((u) => u.userId === selectedUserId);

  const handleSubmit = () => {
    if (!selectedUser) return;
    addMember.mutate(
      {
        userId: selectedUser.userId,
        email: selectedUser.email,
        givenName: selectedUser.givenName,
        familyName: selectedUser.familyName,
      },
      { onSuccess: () => handleClose() }
    );
  };

  const handleClose = () => {
    setSelectedUserId('');
    onClose();
  };

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="sm">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('TEAMS.ADD_MEMBER_TITLE')}
      </h2>

      <div className="mt-4">
        {usersLoading ? (
          <div className="flex justify-center py-4">
            <Spinner size="sm" />
          </div>
        ) : (
          <Select
            label={t('TEAMS.SELECT_USER_LABEL')}
            selectedKey={selectedUserId}
            onSelectionChange={(key) => setSelectedUserId(String(key))}
            placeholder={t('TEAMS.SELECT_USER_PLACEHOLDER')}
            items={filteredUsers.map((u) => ({
              id: u.userId,
              label: [u.givenName, u.familyName].filter(Boolean).join(' ') || u.email || u.userId,
              email: u.email,
            }))}
          >
            {(item) => (
              <SelectItem id={item.id} textValue={item.label}>
                <div className="flex flex-col">
                  <span>{item.label}</span>
                  {item.email && (
                    <span className="text-xs text-[var(--color-text-secondary)]">{item.email}</span>
                  )}
                </div>
              </SelectItem>
            )}
          </Select>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!selectedUserId}
          isPending={addMember.isPending}
        >
          {t('common:ACTIONS.ADD')}
        </Button>
      </div>
    </Dialog>
  );
}
