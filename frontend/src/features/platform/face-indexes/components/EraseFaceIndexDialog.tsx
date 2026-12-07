/**
 * EraseFaceIndexDialog — delete a custom face index and every face vector in it.
 *
 * Irreversible and biometric, so it is deliberately slow to get through: the
 * administrator sees how many identities and faces go with the index and retypes the
 * slug exactly before the button enables. Once requested the dialog stays open and
 * polls the job — the API only marks the row `erasing`; the erasure worker, the sole
 * principal holding `DeleteCollection`, does the deleting and reports progress per step.
 */

import { useCallback, useState } from 'react';
import { AlertTriangle, CheckCircle2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Checkbox, Dialog, Input, Spinner, toast } from '@/shared/components/ui/primitives';
import { useFaceIndexErasure, useRequestFaceIndexErasure } from '../api';
import type { FaceIndex } from '../types';

interface EraseFaceIndexDialogProps {
  tenantId: string;
  index: FaceIndex;
  onClose: () => void;
}

export function EraseFaceIndexDialog({ tenantId, index, onClose }: EraseFaceIndexDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const [typedSlug, setTypedSlug] = useState('');
  const [ack, setAck] = useState(false);
  // Poll only once a job exists — for an index already `erasing` when the dialog opened,
  // straight away; otherwise after the request succeeds.
  const [polling, setPolling] = useState(index.status === 'erasing');

  const request = useRequestFaceIndexErasure(tenantId);
  const {
    data: job,
    isError: jobError,
    isRefetchError: jobRefetchError,
    isFetching: jobFetching,
    refetch: retryJob,
  } = useFaceIndexErasure(tenantId, polling ? index.indexSlug : null);

  const slugMatches = typedSlug.trim() === index.indexSlug;
  const canErase = slugMatches && ack && !request.isPending && !polling;
  const status = job?.status;
  const completed = status === 'completed';
  const active = status === 'requested' || status === 'running';
  const terminalStatus = status === 'failed' || status === 'cancelled' ? status : undefined;
  const invalidStatus = job !== undefined && !completed && !active && terminalStatus === undefined;

  const handleConfirm = useCallback(() => {
    if (!canErase) return;
    request.mutate(
      { indexSlug: index.indexSlug },
      {
        onSuccess: (started) => {
          logger.info('[EraseFaceIndexDialog] Erasure requested', {
            tenantId,
            indexSlug: index.indexSlug,
            erasureJobId: started.erasureJobId,
          });
          setPolling(true);
        },
        onError: (error) => {
          logger.error('[EraseFaceIndexDialog] Erasure request failed', {
            tenantId,
            indexSlug: index.indexSlug,
            error,
          });
          toast.error(t('FACE_INDEXES.TOAST.ERASE_FAILED'));
        },
      }
    );
  }, [canErase, request, index.indexSlug, tenantId, t]);

  const steps = Object.entries(job?.stepCounts ?? {});

  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={t('FACE_INDEXES.ERASE')}>
      <div className="flex items-center gap-2 mb-4">
        <AlertTriangle className="w-5 h-5 text-danger" aria-hidden="true" />
        <h2 className="text-lg font-semibold text-text">{t('FACE_INDEXES.ERASE')}</h2>
      </div>

      {polling ? (
        <div className="space-y-3" data-testid="face-index-erasure-progress">
          <p className="text-sm font-semibold text-text">{index.displayName}</p>
          {completed ? (
            <div className="flex items-center gap-2 text-success">
              <CheckCircle2 className="w-5 h-5" aria-hidden="true" />
              <p className="text-sm">{t('FACE_INDEXES.ERASURE.COMPLETED')}</p>
            </div>
          ) : terminalStatus ? (
            <div role="alert">
              <p className="text-sm text-danger">{t('FACE_INDEXES.ERASURE.TERMINAL_STATUS')}</p>
            </div>
          ) : jobError || jobRefetchError || invalidStatus ? (
            <div className="space-y-2" role="alert">
              <p className="text-sm text-danger">{t('FACE_INDEXES.ERASURE.STATUS_UNAVAILABLE')}</p>
              <Button variant="ghost" onPress={() => void retryJob()} isDisabled={jobFetching}>
                {t('common:ACTIONS.RETRY')}
              </Button>
            </div>
          ) : (
            <div className="flex items-center gap-2 text-text-secondary">
              <Spinner size="sm" />
              <p className="text-sm" role="status">
                {t('FACE_INDEXES.ERASURE.RUNNING', {
                  status: job?.status ?? t('FACE_INDEXES.ERASURE.STATUS_REQUESTED'),
                })}
              </p>
            </div>
          )}
          {steps.length > 0 ? (
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
              {steps.map(([step, count]) => (
                <div key={step} className="contents">
                  <dt className="font-mono text-text-secondary">{step}</dt>
                  <dd className="text-right text-text">{count}</dd>
                </div>
              ))}
            </dl>
          ) : null}
        </div>
      ) : (
        <div className="space-y-3">
          <p className="text-text-secondary">{t('FACE_INDEXES.ERASE_CONFIRM')}</p>
          <p className="text-sm font-semibold text-text">{index.displayName}</p>
          <div className="p-3 rounded-lg bg-danger/10 border border-danger/20 space-y-1">
            <p className="text-sm text-danger">
              {t('FACE_INDEXES.ERASE_WARNING', {
                identities: index.identityCount,
                faces: index.faceCount,
              })}
            </p>
            {index.identityCountCapped ? (
              <p className="text-xs text-danger">{t('FACE_INDEXES.IDENTITY_COUNT_CAPPED')}</p>
            ) : null}
          </div>

          <Input
            label={t('FACE_INDEXES.ERASE_TYPE_SLUG', { slug: index.indexSlug })}
            value={typedSlug}
            onChange={setTypedSlug}
            placeholder={index.indexSlug}
            inputClassName="font-mono"
            autoComplete="off"
          />

          <Checkbox isSelected={ack} onChange={setAck}>
            {t('FACE_INDEXES.ERASE_ACK')}
          </Checkbox>
        </div>
      )}

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={request.isPending}>
          {polling ? t('common:ACTIONS.CLOSE') : t('common:ACTIONS.CANCEL')}
        </Button>
        {!polling ? (
          <Button
            variant="danger"
            onPress={handleConfirm}
            isDisabled={!canErase}
            data-testid="face-index-erase-confirm"
          >
            {request.isPending ? t('common:STATUS.LOADING') : t('FACE_INDEXES.ERASE')}
          </Button>
        ) : null}
      </div>
    </Dialog>
  );
}
