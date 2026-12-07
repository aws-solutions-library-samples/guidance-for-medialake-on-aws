/**
 * TeamPicker — choose the team an agent belongs to, by name.
 *
 * The create and edit forms used to offer a free-text "Team ID" input. A team id
 * is a system key (`tm-…`), not something a person has at hand, so the field
 * collected either a guess the server could not resolve or nothing. The picker
 * lists the tenant's active teams by friendly name and stores the id.
 *
 * The team is optional — an agent with no team is tenant-wide — so the control is
 * clearable. An id that is set but no longer in the list (a deleted team, or a
 * list the viewer cannot fully see) stays selectable under its raw id rather than
 * disappearing, so an existing assignment is never silently dropped by opening the
 * form.
 */

import { useMemo } from 'react';
import { Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useTeams } from '@/features/settings/teams/api';

interface TeamPickerProps {
  /** Selected team id, or empty for no team. */
  value: string;
  onChange: (teamId: string) => void;
  isDisabled?: boolean;
}

export function TeamPicker({ value, onChange, isDisabled }: TeamPickerProps) {
  const { t } = useI18n(['agents', 'common']);
  const { data: teams, isLoading } = useTeams();

  const items = useMemo(() => {
    const listed = (Array.isArray(teams) ? teams : [])
      .filter((team) => team.status === 'active')
      .map((team) => ({ id: team.teamId, name: team.name }));
    if (value && !listed.some((item) => item.id === value)) {
      return [{ id: value, name: value }, ...listed];
    }
    return listed;
  }, [teams, value]);

  return (
    <Select
      label={t('TEAM_PICKER.LABEL')}
      items={items}
      selectedKey={value || null}
      onSelectionChange={(key) => onChange(key === null ? '' : key)}
      placeholder={isLoading ? t('common:STATUS.LOADING') : t('TEAM_PICKER.PLACEHOLDER')}
      isDisabled={isDisabled || isLoading}
      // A locked picker must not offer "Clear": the shared Select renders the
      // clear button regardless of `isDisabled`, so the affordance is withheld here.
      {...(isDisabled
        ? {}
        : { clearAction: { label: t('common:ACTIONS.CLEAR'), testId: 'team-picker-clear' } })}
    >
      {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
    </Select>
  );
}
