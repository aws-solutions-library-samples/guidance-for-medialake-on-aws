/**
 * GeneratedByCard — what made a generated asset, from its own provenance stamp.
 *
 * Reads the ONE stamp recorded when the asset's original representation was
 * registered (`representation.provenance`, delivered with the asset read — no
 * second call). For media saved from a model generation the Models service
 * declared that stamp before landing the bytes, so it names the model and
 * provider as they were called when it ran, the prompt as sent, the parameters
 * the caller chose, the source assets and the user who saved it.
 *
 * Friendly names first; ids are secondary technical detail. The prompt sits in a
 * collapsible block: the stamp keeps at most 4096 characters of it (the
 * contract's cap) and the block says when that cut applies. An asset saved before
 * provenance was declared has only what its object tags carried — ids, no names
 * and no prompt — and renders that honestly rather than nothing.
 *
 * Gated on the same ability as the rest of the asset (`read` on `Asset`): a
 * person who can read the asset can read how it was made.
 */

import { memo, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronDown } from 'lucide-react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { useAssetPermissions } from '@/authorization';
import { useDisclosureCommand, type DisclosureCommand } from '@/shared/components/panel';
import { formatDateTime, formatTimestampFull } from '@/shared/utils';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import {
  generationContribution,
  providerId,
  type GenerationContribution,
  type Provenance,
} from '@/shared/provenance/types';
import type { Asset } from '../../../types';
import { originalRepresentation } from './metadata-model';

export interface GeneratedByCardProps {
  asset: Asset;
  disclosure?: DisclosureCommand | null;
}

/** Characters of the prompt shown in the collapsed summary line. */
const PROMPT_PREVIEW_CHARS = 120;

function modelName(c: GenerationContribution): string {
  return c.model.nameAtWrite || c.model.coordinate?.split('/').slice(1).join('/') || c.model.id;
}

function Fact({
  label,
  value,
  detail,
  title,
  testId,
}: {
  label: string;
  value: ReactNode;
  detail?: string;
  title?: string;
  testId: string;
}) {
  return (
    <div className="flex flex-col gap-0.5" data-testid={testId}>
      <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
        {label}
      </span>
      <span className="text-[13px] text-text" title={title}>
        {value}
      </span>
      {detail && (
        <span className="break-all font-mono text-[10px] text-text-tertiary">{detail}</span>
      )}
    </div>
  );
}

export const GeneratedByCard = memo(function GeneratedByCard({
  asset,
  disclosure = null,
}: GeneratedByCardProps) {
  const { t } = useI18n(['assets']);
  const { canRead } = useAssetPermissions();
  const { resolveUser } = useUserLabels();
  const { isOpen: open, toggle } = useDisclosureCommand(disclosure, true);
  const [promptOpen, setPromptOpen] = useState(false);

  const stamp: Provenance | null | undefined = originalRepresentation(
    asset.representations
  )?.provenance;
  const contribution = generationContribution(stamp);
  if (!canRead || !stamp || !contribution) return null;

  const name = modelName(contribution);
  const provider = providerId(contribution);
  const providerLabel = contribution.provider?.nameAtWrite || provider;
  const when = contribution.invokedAt ?? stamp.writtenAt;
  const savedBy = stamp.origin === 'model' && stamp.actor?.kind === 'user' ? stamp.actor.id : null;
  const prompt = contribution.inlinePrompt;
  const parameters = Object.entries(contribution.parameters ?? {});
  const sources = (stamp.derivedFrom ?? []).filter((d) => d.kind === 'asset' && d.id);
  const legacy = stamp.origin === 'connector';

  return (
    <section
      className="rounded-xl border border-border bg-surface/60 px-3 py-2.5"
      aria-label={t('DETAIL.SHELL.METADATA.GENERATED_BY')}
      data-testid="generated-by-card"
    >
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        className={clsx(
          'flex w-full items-center gap-2 text-left',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm'
        )}
      >
        <span className="text-sm font-bold text-text">
          {t('DETAIL.SHELL.METADATA.GENERATED_BY')}
        </span>
        <span className="ml-auto truncate text-[11px] text-text-secondary">{name}</span>
        <ChevronDown
          size={12}
          aria-hidden="true"
          className={clsx(
            'flex-shrink-0 text-text-tertiary transition-transform duration-150',
            !open && '-rotate-90'
          )}
        />
      </button>

      {open && (
        <div className="mt-2 flex flex-col gap-2.5">
          <Fact
            testId="generated-by-model"
            label={t('DETAIL.SHELL.METADATA.GENERATED_MODEL')}
            value={name}
            detail={contribution.model.coordinate ?? contribution.model.id}
          />
          {providerLabel && (
            <Fact
              testId="generated-by-provider"
              label={t('DETAIL.SHELL.METADATA.GENERATED_PROVIDER')}
              value={providerLabel}
              detail={providerLabel !== provider ? provider : undefined}
            />
          )}
          {when && (
            <Fact
              testId="generated-by-when"
              label={t('DETAIL.SHELL.METADATA.GENERATED_AT')}
              value={formatDateTime(when)}
              title={formatTimestampFull(when)}
            />
          )}
          {savedBy && (
            <Fact
              testId="generated-by-saved-by"
              label={t('DETAIL.SHELL.METADATA.GENERATED_SAVED_BY')}
              value={resolveUser(savedBy)}
            />
          )}

          <div className="flex flex-col gap-1" data-testid="generated-by-prompt">
            <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
              {t('DETAIL.SHELL.METADATA.GENERATED_PROMPT')}
            </span>
            {prompt ? (
              <>
                <button
                  type="button"
                  onClick={() => setPromptOpen((v) => !v)}
                  aria-expanded={promptOpen}
                  className="flex items-start gap-1.5 rounded-sm text-left text-[12px] text-text-secondary hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                  data-testid="generated-by-prompt-toggle"
                >
                  <ChevronDown
                    size={12}
                    aria-hidden="true"
                    className={clsx(
                      'mt-0.5 flex-shrink-0 transition-transform duration-150',
                      !promptOpen && '-rotate-90'
                    )}
                  />
                  <span className={promptOpen ? 'sr-only' : 'line-clamp-2'}>
                    {Array.from(prompt.text).slice(0, PROMPT_PREVIEW_CHARS).join('')}
                    {Array.from(prompt.text).length > PROMPT_PREVIEW_CHARS ? '…' : ''}
                  </span>
                  {promptOpen && <span>{t('DETAIL.SHELL.METADATA.GENERATED_PROMPT_HIDE')}</span>}
                </button>
                {promptOpen && (
                  <pre
                    className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-background px-2 py-1.5 font-sans text-[12px] text-text"
                    data-testid="generated-by-prompt-text"
                  >
                    {prompt.text}
                  </pre>
                )}
                {prompt.truncated && (
                  <span
                    className="text-[10px] text-text-tertiary"
                    data-testid="generated-by-prompt-truncated"
                  >
                    {t('DETAIL.SHELL.METADATA.GENERATED_PROMPT_TRUNCATED', {
                      shown: Array.from(prompt.text).length,
                      total: prompt.length,
                    })}
                  </span>
                )}
              </>
            ) : (
              <span
                className="text-[12px] text-text-tertiary"
                data-testid="generated-by-prompt-missing"
              >
                {legacy
                  ? t('DETAIL.SHELL.METADATA.GENERATED_PROMPT_NOT_RECORDED_LEGACY')
                  : t('DETAIL.SHELL.METADATA.GENERATED_PROMPT_NONE')}
              </span>
            )}
          </div>

          {parameters.length > 0 && (
            <div className="flex flex-col gap-1" data-testid="generated-by-parameters">
              <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                {t('DETAIL.SHELL.METADATA.GENERATED_PARAMETERS')}
              </span>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[12px]">
                {parameters.map(([key, value]) => (
                  <div key={key} className="contents">
                    <dt className="font-mono text-[11px] text-text-tertiary">{key}</dt>
                    <dd className="break-words text-text">
                      {Array.isArray(value) ? value.join(', ') : String(value)}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          )}

          {sources.length > 0 && (
            <div className="flex flex-col gap-1" data-testid="generated-by-sources">
              <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                {t('DETAIL.SHELL.METADATA.GENERATED_SOURCES')}
              </span>
              <ul className="flex flex-col gap-0.5">
                {sources.map((source) => (
                  <li key={source.id}>
                    <Link
                      to="/assets/$assetId"
                      params={{ assetId: source.id }}
                      className="break-all font-mono text-[11px] text-primary hover:underline"
                    >
                      {source.id}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <Fact
            testId="generated-by-job"
            label={t('DETAIL.SHELL.METADATA.GENERATED_JOB')}
            value={
              <span className="break-all font-mono text-[11px]">{contribution.invocationId}</span>
            }
          />
        </div>
      )}
    </section>
  );
});
