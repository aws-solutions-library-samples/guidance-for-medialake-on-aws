/**
 * DerivedFacets — read-only summary of a prompt's routing facets.
 *
 * `capabilityRequirements` is the derived one: a prompt that renders an image
 * segment needs multimodal whether or not its author says so, so it is computed
 * from the content at save and publish and never asserted. This is the same set the
 * Models Service applies as its capability gate, so an author reading it can tell in
 * advance which destinations will qualify.
 *
 * `category` and `modalityIo` are authored (see {@link ./FacetsEditor}) and shown
 * here for the read-only surfaces — catalog rows, version views, compile results.
 */

import { useI18n } from '@/i18n';
import { Chip } from '@/shared/components/ui/primitives';
import type { CapabilityFacet, CapabilityRequirements, ModalityIo, PromptCategory } from '../types';
import {
  CAPABILITY_FACETS,
  capabilityLabelKey,
  categoryLabelKey,
  inputModalityLabelKey,
  outputModalityLabelKey,
} from '../utils/labels';

interface DerivedFacetsProps {
  category: PromptCategory;
  modalityIo: ModalityIo;
  capabilityRequirements: CapabilityRequirements;
  /** Hide capabilities that are `false` (compact mode for list rows). */
  onlyActiveCapabilities?: boolean;
}

export function DerivedFacets({
  category,
  modalityIo,
  capabilityRequirements,
  onlyActiveCapabilities = true,
}: DerivedFacetsProps) {
  const { t } = useI18n('prompts');

  const facets: CapabilityFacet[] = onlyActiveCapabilities
    ? CAPABILITY_FACETS.filter((facet) => capabilityRequirements[facet])
    : [...CAPABILITY_FACETS];

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-text-secondary">{t('FACETS.CATEGORY')}</span>
        <Chip size="sm" className="bg-primary/15 text-primary">
          {t(categoryLabelKey(category))}
        </Chip>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-text-secondary">{t('FACETS.INPUT')}</span>
        {modalityIo.input.length === 0 ? (
          <span className="text-xs text-text-secondary">{'—'}</span>
        ) : (
          modalityIo.input.map((modality) => (
            <Chip key={`in-${modality}`} size="sm" className="bg-surface text-text-secondary">
              {t(inputModalityLabelKey(modality))}
            </Chip>
          ))
        )}
        <span className="text-xs text-text-secondary ml-2">{t('FACETS.OUTPUT')}</span>
        {modalityIo.output.length === 0 ? (
          <span className="text-xs text-text-secondary">{'—'}</span>
        ) : (
          modalityIo.output.map((modality) => (
            <Chip key={`out-${modality}`} size="sm" className="bg-surface text-text-secondary">
              {t(outputModalityLabelKey(modality))}
            </Chip>
          ))
        )}
      </div>

      <div className="space-y-1">
        <span className="text-xs text-text-secondary">{t('FACETS.CAPABILITIES')}</span>
        {facets.length === 0 ? (
          <p className="text-xs text-text-secondary">{t('FACETS.NO_CAPABILITIES')}</p>
        ) : (
          <div className="flex flex-wrap gap-1">
            {facets.map((facet) => (
              <Chip
                key={facet}
                size="sm"
                className={
                  capabilityRequirements[facet]
                    ? 'bg-status-info-bg text-status-info-text'
                    : 'bg-surface text-text-secondary'
                }
              >
                {t(capabilityLabelKey(facet))}
              </Chip>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
