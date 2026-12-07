/**
 * CreateTeamDialog
 *
 * Dialog form for creating a new team with name, description,
 * department, visibility, and permission set assignments.
 *
 * Permission sets are granted through the guarded assignment endpoint AFTER the
 * team exists (POST /permissions/{ps}/teams). The team record's own
 * `assignedPermissionSets` column grants nothing — it is legacy display metadata
 * — so writing the picker's selection only there used to create teams whose
 * members had no permissions at all.
 */

import { useState } from 'react';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useAssignTeamPermissionSets, useCreateTeam } from '../api';
import { PermissionSetPicker } from './PermissionSetPicker';
import type { CreateTeamInput } from '../types';

interface CreateTeamDialogProps {
  isOpen: boolean;
  onClose: () => void;
}

export function CreateTeamDialog({ isOpen, onClose }: CreateTeamDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const createTeam = useCreateTeam();
  const assignSets = useAssignTeamPermissionSets();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [department, setDepartment] = useState('');
  const [visibility, setVisibility] = useState<'public' | 'private'>('public');
  const [permissionSets, setPermissionSets] = useState<string[]>([]);

  const isValid = name.trim().length >= 1 && name.trim().length <= 255;
  const isBusy = createTeam.isPending || assignSets.isPending;

  const handleSubmit = () => {
    const input: CreateTeamInput = {
      name: name.trim(),
      description: description.trim() || undefined,
      department: department.trim() || undefined,
      visibility,
      assignedPermissionSets: permissionSets,
    };

    createTeam.mutate(input, {
      onSuccess: async (created) => {
        const team = created as { teamId?: string; creatorMembershipFailed?: boolean } | undefined;
        // Grant the picked sets now that the team id is known. Failures are
        // reported, not hidden: the team exists, the admin finishes on its page.
        let failedSets: string[] = [];
        if (team?.teamId && permissionSets.length > 0) {
          ({ failed: failedSets } = await assignSets.mutateAsync({
            teamId: team.teamId,
            permissionSetIds: permissionSets,
          }));
        }
        // The team was created, but if the creator's auto-membership add failed
        // warn the admin so they can add the creator manually —
        // otherwise the creator may lack the permissions team membership confers.
        if (team?.creatorMembershipFailed) {
          toast.warning(t('TEAMS.CREATE_CREATOR_MEMBERSHIP_FAILED'));
        } else if (failedSets.length > 0) {
          toast.warning(t('TEAMS.CREATE_ASSIGN_SETS_FAILED', { count: failedSets.length }));
        } else {
          toast.success(t('TEAMS.CREATE_SUCCESS'));
        }
        handleClose();
      },
      onError: () => {
        toast.error(t('TEAMS.CREATE_ERROR'));
      },
    });
  };

  const handleClose = () => {
    setName('');
    setDescription('');
    setDepartment('');
    setVisibility('public');
    setPermissionSets([]);
    onClose();
  };

  const visibilityOptions = [
    { id: 'public', label: t('TEAMS.VISIBILITY.PUBLIC') },
    { id: 'private', label: t('TEAMS.VISIBILITY.PRIVATE') },
  ];

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{t('TEAMS.CREATE_TITLE')}</h2>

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

        <PermissionSetPicker value={permissionSets} onChange={setPermissionSets} />
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid} isPending={isBusy}>
          {t('common:ACTIONS.CREATE')}
        </Button>
      </div>
    </Dialog>
  );
}
