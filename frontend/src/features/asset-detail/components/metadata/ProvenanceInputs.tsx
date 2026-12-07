/**
 * ProvenanceInputs — the consumed-input list for a produced representation.
 *
 * Extracted because two surfaces render it: the inline provenance detail on a
 * run card's produced row, and the standalone {@link ProvenanceLine} card for a
 * representation whose producing run is not on screen. Both must honour the same
 * rule, so both must share the same code.
 *
 * THE RULE (cardinality honesty): an input the viewer cannot read is
 * returned by the API as an opaque `{redacted: true}` stub and MUST render as a
 * visible redacted entry. Dropping it would silently understate how many inputs
 * a representation had, which is a different and worse answer than "there is one
 * here you may not see".
 */

import { EyeOff, Image as ImageIcon } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { ProvenanceInput } from '../../api/provenance';

/** One consumed input: identity chip when readable, redacted marker when not. */
export function InputEntry({ input }: { input: ProvenanceInput }) {
  const { t } = useI18n(['assets']);

  if (input.redacted) {
    return (
      <li
        className={clsx(
          'flex items-center gap-1.5 rounded-md border border-dashed border-border',
          'px-2 py-1 text-xs italic text-text-secondary'
        )}
        data-testid="provenance-input-redacted"
        title={t('PROVENANCE.REDACTED_INPUT_HINT')}
      >
        <EyeOff aria-hidden className="h-3.5 w-3.5" />
        <span>{t('PROVENANCE.REDACTED_INPUT')}</span>
      </li>
    );
  }

  return (
    <li
      className={clsx(
        'flex items-center gap-1.5 rounded-md border border-border bg-surface',
        'px-2 py-1 text-xs text-text'
      )}
      data-testid="provenance-input"
    >
      <ImageIcon aria-hidden className="h-3.5 w-3.5 text-text-secondary" />
      <span className="font-mono">{input.representationId}</span>
    </li>
  );
}

export interface ProvenanceInputsProps {
  inputs: ProvenanceInput[];
  /** Smaller heading for the inline (in-card) placement. */
  compact?: boolean;
}

/**
 * The heading + list, or nothing when there are no inputs.
 *
 * An empty list renders NOTHING rather than an "inputs: none" row. Today it is
 * always empty for pipeline-registered representations — the middleware stamps
 * `consumed` only from `{{assets.*}}` config references, and the register nodes
 * address their input as `{{nodes.*.output.asset_id}}` — so a permanent "none"
 * row would read as a fact about the asset when it is a gap in collection.
 */
export function ProvenanceInputs({ inputs, compact = false }: ProvenanceInputsProps) {
  const { t } = useI18n(['assets']);
  if (inputs.length === 0) return null;

  return (
    <div>
      <h6 className={clsx('font-medium text-text-secondary', compact ? 'text-[10px]' : 'text-xs')}>
        {t('PROVENANCE.INPUTS')}{' '}
        <span aria-hidden>({t('PROVENANCE.INPUTS_COUNT', { count: inputs.length })})</span>
      </h6>
      <ul className="mt-1 flex flex-wrap gap-1.5" data-testid="provenance-inputs">
        {inputs.map((input, index) => (
          <InputEntry key={input.representationId ?? `redacted-${index}`} input={input} />
        ))}
      </ul>
    </div>
  );
}
