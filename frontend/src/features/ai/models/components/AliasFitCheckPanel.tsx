/**
 * The fit verdicts an alias write produced for its followers: every
 * prompt that recommends the alias and every pipeline binding running on it, checked
 * against each enabled route before the save. Shown after Save so the author sees
 * what the re-point broke; followers past the cap are reported as unchecked.
 */

import { useI18n } from '@/i18n';
import { Chip } from '@/shared/components/ui/primitives';
import type { AliasFitCheck } from '../types';

const VERDICT_CLASSES: Record<string, string> = {
  works: 'bg-status-success-bg text-status-success-text',
  works_with_adaptations: 'bg-status-warning-bg text-status-warning-text',
  cannot_run: 'bg-status-error-bg text-status-error-text',
  unchecked: 'bg-surface text-text-secondary',
};

export function AliasFitCheckPanel({ fitCheck }: { fitCheck: AliasFitCheck }) {
  const { t } = useI18n('workflows');
  if (fitCheck.followers === 0) {
    return <p className="text-sm text-text-secondary">{t('AI_MODELS.FIT.NO_FOLLOWERS')}</p>;
  }
  return (
    <div className="flex flex-col gap-2" data-testid="alias-fit-check">
      <p
        className={`text-sm ${fitCheck.cannotRun > 0 ? 'text-status-error-text' : 'text-text-secondary'}`}
      >
        {t('AI_MODELS.FIT.SUMMARY', {
          followers: fitCheck.followers,
          cannotRun: fitCheck.cannotRun,
          unchecked: fitCheck.unchecked,
        })}
      </p>
      <ul className="flex flex-col gap-1 text-sm">
        {fitCheck.verdicts.map((v, i) => (
          <li key={i} className="rounded border border-border p-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-text">
                {v.kind === 'binding'
                  ? t('AI_MODELS.FIT.BINDING', {
                      pipeline: v.pipelineName || v.pipelineId,
                      node: v.nodeId,
                    })
                  : t('AI_MODELS.FIT.PROMPT', {
                      prompt: v.promptId,
                      version: v.promptVersion ?? '',
                    })}
              </span>
              {v.routes.map((r) => (
                <Chip
                  key={`${r.providerId}:${r.providerModelId}`}
                  size="sm"
                  className={VERDICT_CLASSES[r.verdict]}
                >
                  {r.providerModelId}: {t(`AI_MODELS.FIT.${r.verdict.toUpperCase()}`)}
                </Chip>
              ))}
            </div>
            {v.routes
              .filter((r) => r.reason)
              .map((r) => (
                <p
                  key={`${r.providerModelId}-reason`}
                  className="mt-1 text-xs text-status-error-text"
                >
                  {r.reason}
                </p>
              ))}
          </li>
        ))}
      </ul>
    </div>
  );
}
