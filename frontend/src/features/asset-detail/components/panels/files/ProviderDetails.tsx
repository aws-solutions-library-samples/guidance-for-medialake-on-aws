/**
 * ProviderDetails — what a provider said about a rendition, a component or a technical
 * entry: "Provider details · {provider} · {schema}" over `data` as key/value rows.
 *
 * Generic over every provider: `data`'s keys are shown through `humanizeFieldLabel` and
 * its values through `formatFieldValue`; nested values render as compact JSON. Nothing
 * here branches on a provider name.
 */

import { memo } from 'react';
import type { FormatSource } from '@/shared/utils/fieldValue';
import { useI18n } from '@/i18n';
import type { ProviderFacts } from '../../../types/asset.types';
import { useNamespaceFormats } from '../../../api/namespace-catalog';
import { TECHNICAL_PREFIX } from './deck-utils';
import { providerFactRows } from './technical-model';

export interface ProviderDetailsProps {
  facts: ProviderFacts;
  /** A tighter, collapsed-by-default form for a technical entry's facts. */
  compact?: boolean;
  /** The owning representation's own `technicalFormats`, tried before the technical blocks. */
  formats?: FormatSource;
}

export const ProviderDetails = memo(function ProviderDetails({
  facts,
  compact = false,
  formats,
}: ProviderDetailsProps) {
  const { t } = useI18n(['assets']);
  const rows = providerFactRows(facts, [formats, useNamespaceFormats(TECHNICAL_PREFIX)]);
  return (
    <details
      className={compact ? 'mt-0.5 text-[10px]' : 'mt-2 border-t border-border/60 pt-2 text-[11px]'}
      data-testid="provider-details"
    >
      <summary className="cursor-pointer rounded-sm font-semibold text-text-secondary hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
        {t('DETAIL.SHELL.FILES.RENDITIONS.PROVIDER_DETAILS')} · {facts.provider} · {facts.schema}
      </summary>
      {rows.length > 0 && (
        <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
          {rows.map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                {key}
              </dt>
              <dd className="min-w-0 break-all font-mono text-[10px] text-text-secondary">
                {value}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </details>
  );
});
