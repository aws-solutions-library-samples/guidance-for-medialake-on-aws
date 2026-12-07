/**
 * EditTeamDialog
 *
 * Dialog form for editing team metadata (name, description,
 * department, visibility). Permission-set assignments are NOT edited here:
 * they live in the permissions domain and are managed on the team's page
 * (TeamPermissionSets), which reads the authoritative assignment records.
 * The team record's `assignedPermissionSets` column is stale legacy metadata.
 * Gated by useTeamPermissions().canUpdate.
 */

import { useState, useMemo } from 'react';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useTeamPermissions } from '@/authorization';
import { useUpdateTeam } from '../api';
import type { Team, UpdateTeamInput } from '../types';

interface EditTeamDialogProps {
  isOpen: boolean;
  onClose: () => void;
  team: Team;
}

export function EditTeamDialog({ isOpen, onClose, team }: EditTeamDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const { canUpdate } = useTeamPermissions();
  const updateTeam = useUpdateTeam();

  // Derive initial values from team prop — reset when dialog opens with a new team
  const initialValues = useMemo(
    () => ({
      name: team.name,
      description: team.description,
      department: team.department,
      visibility: team.visibility as 'public' | 'private',
    }),
    [team.name, team.description, team.department, team.visibility]
  );

  const [name, setName] = useState(initialValues.name);
  const [description, setDescription] = useState(initialValues.description);
  const [department, setDepartment] = useState(initialValues.department);
  const [visibility, setVisibility] = useState(initialValues.visibility);

  // Reset form when team changes (dialog re-opens with different team)
  const [prevTeamId, setPrevTeamId] = useState(team.teamId);
  if (team.teamId !== prevTeamId) {
    setPrevTeamId(team.teamId);
    setName(team.name);
    setDescription(team.description);
    setDepartment(team.department);
    setVisibility(team.visibility);
  }

  if (!canUpdate) return null;

  const isValid = name.trim().length >= 1 && name.trim().length <= 255;

  const handleSubmit = () => {
    const input: UpdateTeamInput = {
      name: name.trim(),
      description: description.trim(),
      department: department.trim(),
      visibility,
    };

    updateTeam.mutate(
      { id: team.teamId, data: input },
      {
        onSuccess: () => {
          onClose();
        },
      }
    );
  };

  const visibilityOptions = [
    { id: 'public', label: t('TEAMS.VISIBILITY.PUBLIC') },
    { id: 'private', label: t('TEAMS.VISIBILITY.PRIVATE') },
  ];

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{t('TEAMS.EDIT_TITLE')}</h2>

      <div className="mt-4 space-y-4">
        <Input
          label={t('common:LABELS.NAME')}
          value={name}
          onChange={(v) => setName(v)}
          placeholder={t('TEAMS.NAME_PLACEHOLDER')}
          autoFocus
        />

        <TextArea
          label={t('common:LABELS.DESCRIPTION')}
          value={description}
          onChange={(v) => setDescription(v)}
          placeholder={t('TEAMS.DESCRIPTION_PLACEHOLDER')}
        />

        <Input
          label={t('common:LABELS.DEPARTMENT')}
          value={department}
          onChange={(v) => setDepartment(v)}
          placeholder={t('TEAMS.DEPARTMENT_PLACEHOLDER')}
        />

        <Select
          label={t('TEAMS.VISIBILITY_LABEL')}
          selectedKey={visibility}
          onSelectionChange={(key) => setVisibility(key as 'public' | 'private')}
          items={visibilityOptions}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!isValid}
          isPending={updateTeam.isPending}
        >
          {t('common:ACTIONS.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
