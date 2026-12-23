/**
 * PipelineRunAsControl — who a pipeline's collection steps act as when nobody
 * started the run (a schedule, an event).
 *
 * Three choices: the pipeline itself (the default: it reaches collections
 * shared with everyone), the signed-in person, or a team. A run a person
 * starts always acts as that person, whatever is chosen here.
 *
 * The server decides who may set what: a person may name themselves, a team's
 * admin may name the team and a tenant admin may name anyone (403
 * PIPE_RUN_AS_DENIED on save otherwise). While a run-as is set, only someone
 * who could set it may change the pipeline's steps or deploy it; anyone who
 * may edit can clear it. A run-as set to another user (by a tenant admin)
 * stays shown and selectable so an unchanged save round-trips it.
 */

import { useMemo } from 'react';
import { Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useTeams } from '@/features/settings/teams/api';
import type { PipelineRunAs } from '@/features/pipelines/types';
import {
  RUN_AS_ITSELF,
  RUN_AS_ME,
  RUN_AS_OTHER_USER,
  RUN_AS_TEAM,
  runAsChoice,
} from '../utils/runAsChoice';

// Types

export interface PipelineRunAsControlProps {
  /** The pipeline's run-as, or null/undefined when it acts as itself. */
  runAs: PipelineRunAs | null | undefined;
  /** The signed-in person's id, for the "Me" choice. */
  currentUserId: string | undefined;
  /** Called with the new run-as, or null for the pipeline itself. */
  onChange: (runAs: PipelineRunAs | null) => void;
  className?: string;
}

const ITSELF = RUN_AS_ITSELF;
const ME = RUN_AS_ME;
const TEAM = RUN_AS_TEAM;
const OTHER_USER = RUN_AS_OTHER_USER;

// Component

export function PipelineRunAsControl({
  runAs,
  currentUserId,
  onChange,
  className,
}: PipelineRunAsControlProps) {
  const { t } = useI18n(['workflows', 'common']);
  const { data: teams } = useTeams();

  const teamItems = useMemo(
    () =>
      (Array.isArray(teams) ? teams : [])
        .filter((team) => team.status === 'active')
        .map((team) => ({ id: team.teamId, name: team.name })),
    [teams]
  );

  const choice = runAsChoice(runAs, currentUserId);

  const choiceItems = useMemo(
    () => [
      { id: ITSELF, label: t('PIPELINES.RUN_AS.ITSELF') },
      ...(currentUserId ? [{ id: ME, label: t('PIPELINES.RUN_AS.ME') }] : []),
      { id: TEAM, label: t('PIPELINES.RUN_AS.TEAM') },
      // Only offered while it is the stored value: nobody picks another user here.
      ...(choice === OTHER_USER
        ? [{ id: OTHER_USER, label: t('PIPELINES.RUN_AS.OTHER_USER', { id: runAs?.id ?? '' }) }]
        : []),
    ],
    [t, currentUserId, choice, runAs?.id]
  );

  const noteKey =
    choice === ITSELF
      ? 'PIPELINES.RUN_AS.NOTE_ITSELF'
      : choice === TEAM
        ? 'PIPELINES.RUN_AS.NOTE_TEAM'
        : 'PIPELINES.RUN_AS.NOTE_USER';

  return (
    <div className={className}>
      <div className="flex flex-col gap-3">
        <Select
          label={t('PIPELINES.RUN_AS.LABEL')}
          selectedKey={choice}
          onSelectionChange={(key) => {
            if (key === ITSELF) {
              onChange(null);
            } else if (key === ME && currentUserId) {
              onChange({ kind: 'user', id: currentUserId });
            } else if (key === TEAM && choice !== TEAM) {
              // Preselect the first visible team so the value is never
              // "a team" without a team. With no team to pick, nothing changes.
              const first = teamItems[0]?.id;
              if (first) onChange({ kind: 'team', id: first });
            }
          }}
          items={choiceItems}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        {choice === TEAM && runAs && (
          <Select
            label={t('PIPELINES.RUN_AS.TEAM_PICKER_LABEL')}
            selectedKey={runAs.id}
            onSelectionChange={(key) => {
              if (key) onChange({ kind: 'team', id: String(key) });
            }}
            items={
              // Keep the current (possibly not-listed) team selectable.
              teamItems.some((item) => item.id === runAs.id)
                ? teamItems
                : [{ id: runAs.id, name: runAs.id }, ...teamItems]
            }
          >
            {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
          </Select>
        )}

        {choice !== TEAM && teamItems.length === 0 && (
          <p className="text-xs text-text-secondary">{t('PIPELINES.RUN_AS.NO_TEAMS')}</p>
        )}

        <p className="text-xs text-text-secondary" role="note">
          {t(noteKey)}
        </p>
        <p className="text-xs text-text-secondary">{t('PIPELINES.RUN_AS.STARTER_NOTE')}</p>
        {/* The saved setting is read on every call a step makes, so a save is the
            whole change: nothing to deploy and nothing to wait for. */}
        <p className="text-xs text-text-secondary">{t('PIPELINES.RUN_AS.EFFECT_NOTE')}</p>
        {choice !== ITSELF && (
          <p className="text-xs text-text-secondary">{t('PIPELINES.RUN_AS.GUARD_NOTE')}</p>
        )}
      </div>
    </div>
  );
}

export default PipelineRunAsControl;
