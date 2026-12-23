/**
 * Publish the draft: the server's preview, read before anything is written.
 *
 * The server picks the bump by comparing the draft with its base, so this dialog shows what
 * it chose (major, minor or patch), the new version, every change it classified and what
 * depends on the block (live majors, extension blocks, producer lanes). A major starts a new
 * line and leaves older majors live; a minor or patch replaces the live row of its major.
 */

import { useI18n } from '@/i18n';
import { Button, Chip, Dialog, Spinner } from '@/shared/components/ui/primitives';

import { useBlockImpact } from '../api';
import type { PublishPlan } from '../types';

interface PublishDialogProps {
  blockId: string;
  plan: PublishPlan | null;
  isPending: boolean;
  error?: string | null;
  onConfirm: () => void;
  onClose: () => void;
}

const BUMP_VARIANT = { major: 'warning', minor: 'primary', patch: 'soft' } as const;

export function PublishDialog({
  blockId,
  plan,
  isPending,
  error,
  onConfirm,
  onClose,
}: PublishDialogProps) {
  const { t } = useI18n(['schema', 'common']);
  const impact = useBlockImpact(blockId, undefined, plan !== null);
  const title = t('MAJORS.PUBLISH_TITLE');

  return (
    <Dialog isOpen={plan !== null} onClose={onClose} size="lg" aria-label={title}>
      <h2 className="text-lg font-semibold text-text">{title}</h2>
      <p className="mt-1 text-sm text-text-secondary">{t('MAJORS.PUBLISH_DESC')}</p>
      {plan && (
        <div className="mt-4 space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <Chip size="sm" variant={BUMP_VARIANT[plan.bump] ?? 'soft'}>
              {t(`MAJORS.BUMP_KIND_${plan.bump.toUpperCase()}`)}
            </Chip>
            <span className="text-sm text-text">
              {t(`MAJORS.BUMP_${plan.bump.toUpperCase()}`, { version: plan.version })}
            </span>
            {plan.baseVersion && (
              <span className="text-xs text-text-secondary">
                {t('MAJORS.BASE_VERSION', { version: plan.baseVersion })}
              </span>
            )}
          </div>

          <section aria-label={t('MAJORS.CHANGES_TITLE')}>
            <h3 className="mb-1 text-sm font-semibold text-text">{t('MAJORS.CHANGES_TITLE')}</h3>
            <ul className="space-y-1">
              {plan.changes.map((change) => (
                <li
                  key={`${change.kind}:${change.subject}:${change.detail}`}
                  className="flex items-baseline gap-2 text-sm"
                >
                  <Chip size="sm" variant={BUMP_VARIANT[change.bump] ?? 'soft'}>
                    {change.bump}
                  </Chip>
                  <span className="text-text">
                    {t(`MAJORS.CHANGE.${change.kind.toUpperCase()}`, {
                      defaultValue: change.kind,
                    })}
                  </span>
                  <span className="font-mono text-xs text-text-secondary">
                    {change.subject}
                    {change.detail ? ` · ${change.detail}` : ''}
                  </span>
                </li>
              ))}
            </ul>
          </section>

          <section aria-label={t('MAJORS.IMPACT_TITLE')}>
            <h3 className="mb-1 text-sm font-semibold text-text">{t('MAJORS.IMPACT_TITLE')}</h3>
            {impact.isLoading ? (
              <Spinner size="sm" />
            ) : impact.data ? (
              <ImpactList impact={impact.data} />
            ) : (
              <p className="text-xs text-text-secondary">{t('MAJORS.IMPACT_UNAVAILABLE')}</p>
            )}
          </section>

          {error && (
            <p className="rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
              {error}
            </p>
          )}
        </div>
      )}
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={onConfirm} isDisabled={isPending}>
          {isPending ? t('COMMON.SAVING') : t('MAJORS.PUBLISH')}
        </Button>
      </div>
    </Dialog>
  );
}

/** What the schema service knows depends on a block. Shared by publish and archive. */
export function ImpactList({
  impact,
}: {
  impact: {
    liveVersions: Array<{ major: number; version: string; status: string }>;
    extensions: Array<{ blockId: string; namespace: string }>;
    variantLanes: Array<{ blockId: string; namespace: string; method: string }>;
  };
}) {
  const { t } = useI18n(['schema', 'common']);
  const nothing =
    impact.liveVersions.length === 0 &&
    impact.extensions.length === 0 &&
    impact.variantLanes.length === 0;
  if (nothing) {
    return <p className="text-xs text-text-secondary">{t('MAJORS.IMPACT_NONE')}</p>;
  }
  return (
    <ul className="space-y-1 text-xs text-text-secondary">
      {impact.liveVersions.map((live) => (
        <li key={`live-${live.major}`}>
          {t('MAJORS.IMPACT_LIVE', { version: live.version, status: live.status })}
        </li>
      ))}
      {impact.extensions.map((extension) => (
        <li key={`ext-${extension.blockId}`}>
          {t('MAJORS.IMPACT_EXTENSION', { namespace: extension.namespace })}
        </li>
      ))}
      {impact.variantLanes.map((lane) => (
        <li key={`lane-${lane.blockId}`}>
          {t('MAJORS.IMPACT_LANE', { namespace: lane.namespace, method: lane.method })}
        </li>
      ))}
      <li>{t('MAJORS.IMPACT_OTHER_SERVICES')}</li>
    </ul>
  );
}
