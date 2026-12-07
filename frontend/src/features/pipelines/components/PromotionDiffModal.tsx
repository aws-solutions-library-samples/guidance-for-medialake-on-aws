/**
 * PromotionDiffModal — the guarded promote flow.
 *
 * Per approved mockup: source→target header, guard banner (green satisfied /
 * blocking explanation), definition changes as ADDED/MODIFIED/REMOVED badges,
 * variable-overrides before/after table, blast-radius strip, and "Open full
 * diff" into the existing version-compare surface.
 *
 * The diff is SERVER-COMPOSED (usePromotionPreview) and the guard result is
 * server-evaluated — this modal renders decisions, it never computes them.
 * The Promote button calls the alias-move operation, which re-enforces
 * authorize('promote') + the guard server-side; a rejected move surfaces the
 * same error contract as an API-direct call.
 */

import { useCallback, useMemo, useState } from 'react';
import { Dialog, Button, Badge, Spinner } from '@/shared/components/ui/primitives';
import { ArrowRight, ShieldCheck, ShieldAlert, Activity, Zap, Layers } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { usePromotionPreview, usePromoteAlias } from '../api/promotion';
import { isDiffRecorded, type EnvironmentAlias, type VariableOverrideDelta } from '../types';

// Props

export interface PromotionDiffModalProps {
  isOpen: boolean;
  onClose: () => void;
  pipelineId: string;
  /** The alias/environment being promoted INTO (from the pressed chip). */
  targetAlias: EnvironmentAlias;
  /** Candidate version (defaults server-side to the newest). */
  candidateVersion?: number;
  /** Open the existing version-compare surface ("Open full diff"). */
  onOpenFullDiff?: (versionA: number, versionB: number) => void;
}

// Sub-renderers

function DefinitionChangeList({
  items,
  variant,
  label,
}: {
  items: string[];
  variant: 'success' | 'warning' | 'danger';
  label: string;
}) {
  if (items.length === 0) return null;
  return (
    <>
      {items.map((id) => (
        <div key={`${label}-${id}`} className="flex items-center gap-2 py-1">
          <Badge variant={variant}>{label}</Badge>
          <code className="text-xs text-text">{id}</code>
        </div>
      ))}
    </>
  );
}

function OverrideValue({ value }: { value: VariableOverrideDelta['before'] }) {
  const { t } = useI18n('workflows');
  if (value === null || value === undefined) {
    return <span className="text-text-secondary italic">{t('PIPELINES.PROMOTION.NOT_SET')}</span>;
  }
  return <code className="text-xs">{String(value)}</code>;
}

// Component

export function PromotionDiffModal({
  isOpen,
  onClose,
  pipelineId,
  targetAlias,
  candidateVersion,
  onOpenFullDiff,
}: PromotionDiffModalProps) {
  const { t } = useI18n(['workflows', 'common']);
  const [promoteError, setPromoteError] = useState<string | null>(null);

  const targetEnvironment = targetAlias.environment ?? targetAlias.alias;

  const {
    data: preview,
    isLoading,
    isError,
  } = usePromotionPreview(pipelineId, targetEnvironment, candidateVersion, { enabled: isOpen });

  const promoteAlias = usePromoteAlias();

  const guardAllowed = preview?.guard.allowed ?? false;

  const definitionChangeCount = useMemo(() => {
    if (!preview || !isDiffRecorded(preview.definitionDiff)) return 0;
    const { nodes, edges, settings } = preview.definitionDiff;
    return (
      nodes.added.length +
      nodes.modified.length +
      nodes.removed.length +
      edges.added.length +
      edges.modified.length +
      edges.removed.length +
      Object.keys(settings.changed).length
    );
  }, [preview]);

  const changedOverrides = useMemo(
    () => (preview?.variableOverrides ?? []).filter((o) => o.changed),
    [preview]
  );

  const handlePromote = useCallback(() => {
    if (!preview) return;
    setPromoteError(null);
    promoteAlias.mutate(
      {
        pipelineId,
        alias: targetAlias.alias,
        version: preview.candidateVersion,
        environment: targetEnvironment,
      },
      {
        onSuccess: () => {
          logger.info('[PromotionDiffModal] Promotion completed', {
            pipelineId,
            alias: targetAlias.alias,
            version: preview.candidateVersion,
          });
          onClose();
        },
        onError: (error) => {
          logger.error('[PromotionDiffModal] Promotion rejected', { error });
          // Same error contract regardless of entry path — render the
          // server's message verbatim.
          if (ApiError.isApiError(error)) {
            setPromoteError(error.message);
          } else {
            setPromoteError(t('PIPELINES.PROMOTION.GENERIC_ERROR'));
          }
        },
      }
    );
  }, [preview, promoteAlias, pipelineId, targetAlias.alias, targetEnvironment, onClose, t]);

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      className="overflow-y-auto max-h-[85vh]"
      aria-label={t('PIPELINES.PROMOTION.TITLE')}
    >
      {/* Source → Target header */}
      <div className="mb-4 flex items-center gap-2">
        <h2 className="text-lg font-semibold text-text">{t('PIPELINES.PROMOTION.TITLE')}</h2>
      </div>

      {isLoading && (
        <div className="flex items-center justify-center py-10">
          <Spinner size="lg" />
        </div>
      )}

      {isError && !isLoading && (
        <p className="py-6 text-sm text-[var(--color-danger,#dc2626)]">
          {t('PIPELINES.PROMOTION.LOAD_ERROR')}
        </p>
      )}

      {preview && !isLoading && (
        <div className="space-y-4">
          {/* Source → target strip */}
          <div className="flex items-center gap-3 rounded-lg border border-surface-raised-border bg-surface-raised-bg px-3 py-2">
            <div className="flex flex-col">
              <span className="text-xs text-text-secondary">{t('PIPELINES.PROMOTION.SOURCE')}</span>
              <span className="text-sm font-medium text-text">
                {preview.sourceEnvironment ?? t('PIPELINES.PROMOTION.NO_SOURCE')}
                {' · '}
                {t('PIPELINES.ENVIRONMENT_CHIP.VERSION', { version: preview.candidateVersion })}
              </span>
            </div>
            <ArrowRight className="h-4 w-4 shrink-0 text-text-secondary" aria-hidden="true" />
            <div className="flex flex-col">
              <span className="text-xs text-text-secondary">{t('PIPELINES.PROMOTION.TARGET')}</span>
              <span className="text-sm font-medium text-text">
                {preview.targetEnvironment}
                {' · '}
                {preview.currentVersion !== null
                  ? t('PIPELINES.ENVIRONMENT_CHIP.VERSION', { version: preview.currentVersion })
                  : t('PIPELINES.PROMOTION.NOTHING_SERVED')}
              </span>
            </div>
          </div>

          {/* Guard banner — server-evaluated, rendered verbatim */}
          <div
            role="status"
            className={[
              'flex items-start gap-2 rounded-lg border px-3 py-2 text-sm',
              guardAllowed
                ? 'border-[var(--color-success,#16a34a)]/40 bg-[var(--color-success,#16a34a)]/10 text-text'
                : 'border-[var(--color-danger,#dc2626)]/40 bg-[var(--color-danger,#dc2626)]/10 text-text',
            ].join(' ')}
          >
            {guardAllowed ? (
              <ShieldCheck
                className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-success,#16a34a)]"
                aria-hidden="true"
              />
            ) : (
              <ShieldAlert
                className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-danger,#dc2626)]"
                aria-hidden="true"
              />
            )}
            <div>
              <p className="font-medium">
                {guardAllowed
                  ? t('PIPELINES.PROMOTION.GUARD_SATISFIED')
                  : t('PIPELINES.PROMOTION.GUARD_BLOCKED')}
              </p>
              <p className="text-xs text-text-secondary">{preview.guard.reason}</p>
              {!guardAllowed && preview.guard.promotionSources.length > 0 && (
                <p className="mt-1 text-xs text-text-secondary">
                  {t('PIPELINES.PROMOTION.ALLOWED_SOURCES', {
                    sources: preview.guard.promotionSources.join(', '),
                  })}
                </p>
              )}
            </div>
          </div>

          {/* Definition changes */}
          <section aria-label={t('PIPELINES.PROMOTION.DEFINITION_CHANGES')}>
            <div className="mb-1 flex items-center justify-between">
              <h3 className="text-sm font-semibold text-text">
                {t('PIPELINES.PROMOTION.DEFINITION_CHANGES')}
              </h3>
              {onOpenFullDiff && preview.currentVersion !== null && (
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={() =>
                    onOpenFullDiff(preview.currentVersion as number, preview.candidateVersion)
                  }
                >
                  {t('PIPELINES.PROMOTION.OPEN_FULL_DIFF')}
                </Button>
              )}
            </div>
            {!isDiffRecorded(preview.definitionDiff) ? (
              <p className="text-xs text-text-secondary">
                {t('PIPELINES.PROMOTION.DEFINITION_NOT_RECORDED')}
              </p>
            ) : definitionChangeCount === 0 ? (
              <p className="text-xs text-text-secondary">
                {t('PIPELINES.PROMOTION.NO_DEFINITION_CHANGES')}
              </p>
            ) : (
              <div className="rounded-lg border border-border px-3 py-2">
                <DefinitionChangeList
                  items={preview.definitionDiff.nodes.added}
                  variant="success"
                  label={t('PIPELINES.PROMOTION.ADDED')}
                />
                <DefinitionChangeList
                  items={preview.definitionDiff.nodes.modified}
                  variant="warning"
                  label={t('PIPELINES.PROMOTION.MODIFIED')}
                />
                <DefinitionChangeList
                  items={preview.definitionDiff.nodes.removed}
                  variant="danger"
                  label={t('PIPELINES.PROMOTION.REMOVED')}
                />
                {Object.entries(preview.definitionDiff.settings.changed).map(([key, change]) => (
                  <div key={`setting-${key}`} className="flex items-center gap-2 py-1">
                    <Badge variant="warning">{t('PIPELINES.PROMOTION.MODIFIED')}</Badge>
                    <code className="text-xs text-text">{key}</code>
                    <span className="text-xs text-text-secondary">
                      {String(change.old)} <ArrowRight className="inline h-3 w-3" aria-hidden />{' '}
                      {String(change.new)}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Variable overrides before/after */}
          <section aria-label={t('PIPELINES.PROMOTION.OVERRIDES')}>
            <h3 className="mb-1 text-sm font-semibold text-text">
              {t('PIPELINES.PROMOTION.OVERRIDES')}
            </h3>
            {changedOverrides.length === 0 ? (
              <p className="text-xs text-text-secondary">
                {t('PIPELINES.PROMOTION.NO_OVERRIDE_CHANGES')}
              </p>
            ) : (
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-border text-left text-xs text-text-secondary">
                    <th className="py-1.5 pr-2 font-medium">{t('PIPELINES.PROMOTION.VARIABLE')}</th>
                    <th className="py-1.5 pr-2 font-medium">{t('PIPELINES.PROMOTION.BEFORE')}</th>
                    <th className="py-1.5 font-medium">{t('PIPELINES.PROMOTION.AFTER')}</th>
                  </tr>
                </thead>
                <tbody>
                  {changedOverrides.map((o) => (
                    <tr key={o.name} className="border-b border-border last:border-b-0">
                      <td className="py-1.5 pr-2">
                        <code className="text-xs text-primary">{o.name}</code>
                      </td>
                      <td className="py-1.5 pr-2">
                        <OverrideValue value={o.before} />
                      </td>
                      <td className="py-1.5">
                        <OverrideValue value={o.after} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          {/* Blast radius strip */}
          <section
            aria-label={t('PIPELINES.PROMOTION.BLAST_RADIUS')}
            className="flex flex-wrap items-center gap-3 rounded-lg border border-surface-raised-border bg-surface-raised-bg px-3 py-2 text-xs text-text-secondary"
          >
            <span className="flex items-center gap-1">
              <Activity className="h-3.5 w-3.5" aria-hidden="true" />
              {preview.blastRadius.active
                ? t('PIPELINES.PROMOTION.PIPELINE_ACTIVE')
                : t('PIPELINES.PROMOTION.PIPELINE_INACTIVE')}
            </span>
            <span className="flex items-center gap-1">
              <Zap className="h-3.5 w-3.5" aria-hidden="true" />
              {t('PIPELINES.PROMOTION.TRIGGER_COUNT', {
                count: preview.blastRadius.triggerCount,
              })}
            </span>
            <span className="flex items-center gap-1">
              <Layers className="h-3.5 w-3.5" aria-hidden="true" />
              {t('PIPELINES.PROMOTION.LAMBDA_COUNT', { count: preview.blastRadius.lambdaCount })}
            </span>
            {typeof preview.blastRadius.bufferedEventCount === 'number' &&
              preview.blastRadius.bufferedEventCount > 0 && (
                <Badge variant="warning">
                  {t('PIPELINES.PROMOTION.BUFFERED_EVENTS', {
                    count: preview.blastRadius.bufferedEventCount,
                  })}
                </Badge>
              )}
          </section>

          {/* Rejected-move error (same contract as API-direct) */}
          {promoteError && (
            <p role="alert" className="text-sm text-[var(--color-danger,#dc2626)]">
              {promoteError}
            </p>
          )}

          {/* Footer */}
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="ghost" onPress={onClose}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={handlePromote}
              isDisabled={!guardAllowed || promoteAlias.isPending}
            >
              {promoteAlias.isPending ? (
                <Spinner size="sm" />
              ) : (
                t('PIPELINES.PROMOTION.PROMOTE_ACTION')
              )}
            </Button>
          </div>
        </div>
      )}
    </Dialog>
  );
}
