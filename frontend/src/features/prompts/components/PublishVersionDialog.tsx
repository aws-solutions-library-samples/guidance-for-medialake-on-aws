/**
 * Publish dialog: the computed bump and next version, the signature diff
 * in plain language, the bindings a major bump leaves on an older major, release
 * notes, and the labels to move onto the new version. The author may raise the bump
 * (never lower it: the server refuses with a 422).
 */

import { useEffect, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  Dialog,
  Select,
  SelectItem,
  Spinner,
  TextArea,
} from '@/shared/components/ui/primitives';
import { usePublishPreview } from '../api';
import type { Bump, PublishInput } from '../types';

const BUMP_ORDER: Bump[] = ['patch', 'minor', 'major'];

interface PublishVersionDialogProps {
  promptId: string;
  isPending: boolean;
  onClose: () => void;
  onConfirm: (input: PublishInput) => void;
}

export function PublishVersionDialog({
  promptId,
  isPending,
  onClose,
  onConfirm,
}: PublishVersionDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  const preview = usePublishPreview(promptId);
  const [releaseNotes, setReleaseNotes] = useState('');
  const [bump, setBump] = useState<Bump | null>(null);
  const [moveLabels, setMoveLabels] = useState<string[]>([]);

  useEffect(() => {
    preview.mutate(undefined, {
      onSuccess: (data) => {
        setBump(data.bump);
        // `latest` always moves; the others are the author's call.
        setMoveLabels([]);
      },
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on open
  }, []);

  const data = preview.data;
  const computedIndex = data ? BUMP_ORDER.indexOf(data.bump) : 0;
  const allowedBumps = BUMP_ORDER.slice(computedIndex);
  const movable = Object.entries(data?.labels ?? {}).filter(([label]) => label !== 'latest');

  return (
    <Dialog isOpen onClose={onClose} size="lg" aria-label={t('VERSIONS.PUBLISH_DIALOG_TITLE')}>
      <div className="space-y-4" data-testid="publish-dialog">
        <h2 className="text-lg font-semibold text-text">{t('VERSIONS.PUBLISH_DIALOG_TITLE')}</h2>
        {preview.isPending && (
          <div className="flex items-center gap-2 text-sm text-text-secondary">
            <Spinner size="sm" />
            {t('VERSIONS.PREVIEWING')}
          </div>
        )}
        {preview.isError && (
          <p className="text-sm text-status-error-text">
            {preview.error instanceof Error ? preview.error.message : t('VERSIONS.PREVIEW_FAILED')}
          </p>
        )}
        {data && (
          <>
            <div className="rounded-lg border border-border bg-surface p-3 text-sm">
              <p className="font-medium text-text">
                {t('VERSIONS.NEXT_VERSION', {
                  version: data.nextVersion,
                  bump: t(`BUMP.${data.bump.toUpperCase()}`),
                })}
              </p>
              {data.changes.length === 0 ? (
                <p className="mt-1 text-text-secondary">{t('VERSIONS.NO_SIGNATURE_CHANGES')}</p>
              ) : (
                <ul
                  className="mt-1 list-disc pl-5 text-text-secondary"
                  data-testid="publish-changes"
                >
                  {data.changes.map((change, i) => (
                    <li key={i}>
                      <span className="font-medium text-text">
                        {t(`BUMP.${change.bump.toUpperCase()}`)}
                      </span>{' '}
                      · {change.message}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            {data.bump === 'major' && data.bindingsOnOlderMajors.length > 0 && (
              <div
                className="rounded-lg bg-status-warning-bg p-3 text-sm text-status-warning-text"
                data-testid="publish-older-majors"
              >
                <p className="font-medium">
                  {t('VERSIONS.BINDINGS_LEFT_BEHIND', { count: data.bindingsOnOlderMajors.length })}
                </p>
                <ul className="mt-1 list-disc pl-5">
                  {data.bindingsOnOlderMajors.slice(0, 8).map((b) => (
                    <li key={`${b.pipelineId}:${b.nodeId}`}>
                      {b.pipelineName || b.pipelineId} · {b.nodeId} ·{' '}
                      {b.range ?? b.label ?? b.version}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <Select
              label={t('VERSIONS.BUMP')}
              items={allowedBumps.map((id) => ({ id }))}
              selectedKey={bump}
              onSelectionChange={(key) => key && setBump(key as Bump)}
            >
              {(item) => <SelectItem id={item.id}>{t(`BUMP.${item.id.toUpperCase()}`)}</SelectItem>}
            </Select>
            <p className="text-xs text-text-secondary">{t('VERSIONS.BUMP_HELP')}</p>
            {movable.length > 0 && (
              <fieldset className="flex flex-col gap-1">
                <legend className="text-sm font-medium text-text">
                  {t('VERSIONS.MOVE_LABELS')}
                </legend>
                {movable.map(([label, version]) => (
                  <Checkbox
                    key={label}
                    isSelected={moveLabels.includes(label)}
                    onChange={(on) =>
                      setMoveLabels(
                        on ? [...moveLabels, label] : moveLabels.filter((l) => l !== label)
                      )
                    }
                  >
                    {t('VERSIONS.MOVE_LABEL', { label, from: version, to: data.nextVersion })}
                  </Checkbox>
                ))}
              </fieldset>
            )}
          </>
        )}
        <TextArea
          label={t('VERSIONS.CHANGELOG')}
          value={releaseNotes}
          onChange={setReleaseNotes}
          placeholder={t('VERSIONS.CHANGELOG_PLACEHOLDER')}
          rows={3}
        />
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() =>
              onConfirm({ releaseNotes: releaseNotes.trim(), bump: bump ?? undefined, moveLabels })
            }
            isDisabled={isPending || !data}
            isPending={isPending}
            data-testid="publish-confirm"
          >
            {data ? t('VERSIONS.PUBLISH_AS', { version: data.nextVersion }) : t('VERSIONS.PUBLISH')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
