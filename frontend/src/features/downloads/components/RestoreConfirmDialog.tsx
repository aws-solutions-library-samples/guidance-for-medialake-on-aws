/**
 * RestoreConfirmDialog — "these files are archived; restore them?" (DEC-3/DEC-9).
 *
 * Opens when a download comes back `restore_required`. Shows how many files are
 * archived and how big they are, and one choice per retrieval tier with AWS's
 * documented wait. Any user holding `assets:restore` may pick any tier; Expedited is
 * marked as the costlier one.
 *
 * For a fresh selection nothing exists on the server yet: confirming resends the
 * request with the chosen tier (which creates the job and starts the restores), and
 * cancelling leaves nothing behind. For an older job already waiting in
 * `restore_required`, confirming calls `POST downloads/{id}/restore`. Either way the
 * user is told when the download is ready and can follow it in Activity.
 */

import { useState } from 'react';
import { Archive, Clock } from 'lucide-react';
import { Button } from '@/config/design-system';
import { Dialog, Radio, RadioGroup, Spinner } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { useConfirmRestore } from '../api';
import { useDownloads } from '../hooks/useDownloads';
import { useDownloadsActions, useRestorePrompt } from '../store/downloadsStore';
import { formatBytes, formatWaitRange } from '../utils/format';
import { restoreFocusTo } from '../utils/focus';
import type { RetrievalTier } from '../types';

const DEFAULT_TIER: RetrievalTier = 'Standard';

export function RestoreConfirmDialog() {
  const { t, i18n } = useI18n(['assets', 'common']);
  const prompt = useRestorePrompt();
  const { closeRestorePrompt } = useDownloadsActions();
  const confirm = useConfirmRestore();
  const { download, isStarting } = useDownloads();
  const [picked, setPicked] = useState<RetrievalTier | null>(null);

  const restore = prompt?.kind === 'job' ? prompt.job.restore : prompt?.restore;
  const archivedCount =
    prompt?.kind === 'job' ? (prompt.job.archivedCount ?? 0) : (prompt?.archivedCount ?? 0);
  const busy = confirm.isPending || isStarting;
  const tiers = restore?.tiers ?? [];
  const offered = new Set(tiers.map((option) => option.tier));
  const tier: RetrievalTier =
    picked && offered.has(picked)
      ? picked
      : offered.has(DEFAULT_TIER)
        ? DEFAULT_TIER
        : (tiers[0]?.tier ?? DEFAULT_TIER);

  const close = () => {
    const returnFocus = prompt?.returnFocus;
    setPicked(null);
    closeRestorePrompt();
    restoreFocusTo(returnFocus);
  };

  const onConfirm = async () => {
    if (!prompt) return;
    if (prompt.kind === 'selection') {
      // `download` reports the outcome itself (the "restoring" toast with View in
      // Activity, or the error); the dialog only stays open when it failed.
      const result = await download(prompt.items, { ...prompt.options, restoreTier: tier });
      if (result) close();
      return;
    }
    try {
      await confirm.mutateAsync({ jobId: prompt.job.jobId, tier });
      toast.info(t('DOWNLOADS.RESTORE_STARTED_TOAST'), { description: t('DOWNLOADS.TRACK_HINT') });
      close();
    } catch {
      toast.error(t('DOWNLOADS.RESTORE_FAILED'));
    }
  };

  return (
    <Dialog
      isOpen={prompt !== null}
      onClose={close}
      size="md"
      aria-label={t('DOWNLOADS.RESTORE_TITLE')}
    >
      <div className="flex items-center gap-3 mb-4">
        <div className="p-2 rounded-xl bg-warning/10 text-warning">
          <Archive className="w-5 h-5" aria-hidden="true" />
        </div>
        <h2 className="text-xl font-semibold text-text">{t('DOWNLOADS.RESTORE_TITLE')}</h2>
      </div>

      {prompt && (
        <div className="space-y-4 mb-6">
          <p className="text-sm leading-relaxed text-text-secondary">
            {t('DOWNLOADS.RESTORE_BODY', {
              count: restore?.fileCount ?? archivedCount,
              size: formatBytes(restore?.totalBytes ?? 0, i18n.language),
            })}
          </p>
          <RadioGroup
            label={t('DOWNLOADS.RESTORE_TIER_LABEL')}
            value={tier}
            onChange={(value) => setPicked(value as RetrievalTier)}
          >
            {tiers.map((option) => (
              <Radio key={option.tier} value={option.tier}>
                <span className="flex flex-col">
                  <span className="font-medium">
                    {t(`DOWNLOADS.TIER_${option.tier.toUpperCase()}`)}
                  </span>
                  <span className="flex items-center gap-1 text-xs text-text-secondary">
                    <Clock className="w-3 h-3" aria-hidden="true" />
                    {t('DOWNLOADS.TIER_WAIT', {
                      range: formatWaitRange(option.minMinutes, option.maxMinutes, i18n.language),
                    })}
                    {option.tier === 'Expedited' && ` · ${t('DOWNLOADS.TIER_EXPEDITED_COST')}`}
                  </span>
                </span>
              </Radio>
            ))}
          </RadioGroup>
          <p className="text-xs text-text-tertiary">{t('DOWNLOADS.RESTORE_SHARED_NOTE')}</p>
        </div>
      )}

      <div className="flex justify-end gap-2 pt-4">
        <Button variant="ghost" onPress={close} isDisabled={busy}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={() => void onConfirm()}
          isDisabled={busy || tiers.length === 0}
        >
          {busy ? <Spinner size="sm" /> : <Archive className="w-4 h-4" aria-hidden="true" />}
          {t('DOWNLOADS.RESTORE_CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
