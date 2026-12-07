/**
 * RetrieveDialog — "Retrieve…" an offline representation.
 *
 * One choice per retrieval speed S3 offers for the file's class, with AWS's documented
 * wait, and how many days the copy should stay readable (1–30; none for an
 * Intelligent-Tiering archive tier, where the object returns to Frequent Access for
 * good). Hidden without `assets:restore`; the caller gates it.
 */

import { useState } from 'react';
import { Clock, CloudDownload } from 'lucide-react';
import { Button } from '@/config/design-system';
import { Dialog, Input, Radio, RadioGroup } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  formatWaitMinutes,
  useRetrieveRepresentation,
  type RepresentationStorage,
  type RetrievalTier,
} from '../../../api/storageTiering';

const DEFAULT_TIER: RetrievalTier = 'Standard';
const DEFAULT_DAYS = 7;

export interface RetrieveDialogProps {
  isOpen: boolean;
  onClose: () => void;
  assetId: string;
  representation: RepresentationStorage | null;
  subjectName: string;
}

export function RetrieveDialog({
  isOpen,
  onClose,
  assetId,
  representation,
  subjectName,
}: RetrieveDialogProps) {
  const { t } = useI18n(['assets', 'common']);
  const retrieve = useRetrieveRepresentation(assetId);
  const [picked, setPicked] = useState<RetrievalTier | null>(null);
  const [days, setDays] = useState(String(DEFAULT_DAYS));

  const options = representation?.retrievalOptions ?? [];
  const offered = new Set(options.map((o) => o.retrievalTier));
  const tier: RetrievalTier =
    picked && offered.has(picked)
      ? picked
      : offered.has(DEFAULT_TIER)
        ? DEFAULT_TIER
        : (options[0]?.retrievalTier ?? DEFAULT_TIER);
  const chosen = options.find((o) => o.retrievalTier === tier);
  const takesDays = chosen?.takesDays ?? true;
  const daysValue = Number.parseInt(days, 10);
  const daysValid =
    !takesDays || (Number.isInteger(daysValue) && daysValue >= 1 && daysValue <= 30);

  const confirm = async () => {
    if (!representation) return;
    try {
      const result = await retrieve.mutateAsync({
        representationId: representation.representationId,
        retrievalTier: tier,
        days: takesDays ? daysValue : null,
      });
      if (result.status === 'already_readable') {
        toast.info(t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.ALREADY_READABLE'));
      } else {
        toast.success(t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.STARTED_TOAST'), {
          description: result.estimatedWaitMinutes
            ? t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.WAIT', {
                range: formatWaitMinutes(result.estimatedWaitMinutes),
              })
            : undefined,
        });
      }
      onClose();
    } catch (error) {
      logger.error('[RetrieveDialog] retrieval failed', { error });
      toast.error(t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.FAILED'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen && representation != null}
      onClose={onClose}
      size="sm"
      aria-label={t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.TITLE', { name: subjectName })}
    >
      {representation && (
        <div className="flex flex-col gap-4" data-testid="retrieve-dialog">
          <h2 className="flex items-center gap-2 text-base font-semibold text-text">
            <CloudDownload size={16} aria-hidden="true" />
            {t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.TITLE', { name: subjectName })}
          </h2>
          <p className="text-sm text-text-secondary">
            {t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.BODY', {
              storageClass: representation.storageClass,
            })}
          </p>
          <RadioGroup
            label={t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.SPEED_LABEL')}
            value={tier}
            onChange={(value) => setPicked(value as RetrievalTier)}
          >
            {options.map((option) => (
              <Radio
                key={option.retrievalTier}
                value={option.retrievalTier}
                data-testid={`retrieve-speed-${option.retrievalTier}`}
              >
                <span className="flex flex-col">
                  <span className="font-medium">
                    {t(`DOWNLOADS.TIER_${option.retrievalTier.toUpperCase()}`)}
                  </span>
                  <span className="flex items-center gap-1 text-xs text-text-secondary">
                    <Clock className="h-3 w-3" aria-hidden="true" />
                    {t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.WAIT', {
                      range: formatWaitMinutes(option.waitMinutes),
                    })}
                  </span>
                </span>
              </Radio>
            ))}
          </RadioGroup>
          {takesDays ? (
            <label className="flex flex-col gap-1 text-sm">
              <span className="font-medium text-text">
                {t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.DAYS_LABEL')}
              </span>
              <Input
                type="number"
                min={1}
                max={30}
                value={days}
                onChange={setDays}
                aria-label={t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.DAYS_LABEL')}
                data-testid="retrieve-days"
              />
              <span className="text-xs text-text-tertiary">
                {t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.DAYS_HINT')}
              </span>
            </label>
          ) : (
            <p className="text-xs text-text-tertiary">
              {t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.IT_NO_DAYS')}
            </p>
          )}
          <footer className="flex justify-end gap-2">
            <Button size="sm" variant="secondary" onPress={onClose}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              size="sm"
              variant="primary"
              isDisabled={retrieve.isPending || !daysValid || options.length === 0}
              onPress={confirm}
              data-testid="retrieve-confirm"
            >
              {t('DETAIL.SHELL.FILES.RETRIEVE_DIALOG.CONFIRM')}
            </Button>
          </footer>
        </div>
      )}
    </Dialog>
  );
}
