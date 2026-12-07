/**
 * FacetsEditor — the authored routing facets: category and declared modalities.
 *
 * These are *declarations of intent*, not descriptions of the content, which is why
 * they are authored while `capabilityRequirements` is derived. A prompt whose
 * segments are all text but whose declared output is `image` is a text-driven image
 * generation prompt; the content cannot tell you that, only the author can.
 *
 * The derived capabilities are shown alongside so the author can see what their
 * choices imply for destination eligibility before publishing.
 */

import { useI18n } from '@/i18n';
import { Checkbox, CheckboxGroup, Chip } from '@/shared/components/ui/primitives';
import type {
  CapabilityFacet,
  CapabilityRequirements,
  InputModality,
  ModalityIo,
  OutputModality,
  PromptCategory,
} from '../types';
import {
  CAPABILITY_FACETS,
  capabilityLabelKey,
  categoryLabelKey,
  INPUT_MODALITIES,
  inputModalityLabelKey,
  OUTPUT_MODALITIES,
  outputModalityLabelKey,
  PROMPT_CATEGORIES,
} from '../utils/labels';
import { EnumSelect } from './EnumSelect';

interface FacetsEditorProps {
  category: PromptCategory;
  modalityIo: ModalityIo;
  /** Derived server-side; rendered read-only so the author sees the consequence. */
  capabilityRequirements: CapabilityRequirements;
  onCategoryChange: (category: PromptCategory) => void;
  onModalityIoChange: (modalityIo: ModalityIo) => void;
  isDisabled?: boolean;
}

export function FacetsEditor({
  category,
  modalityIo,
  capabilityRequirements,
  onCategoryChange,
  onModalityIoChange,
  isDisabled = false,
}: FacetsEditorProps) {
  const { t } = useI18n('prompts');

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-text">{t('EDITOR.FACETS')}</h3>
        <p className="text-xs text-text-secondary">{t('EDITOR.FACETS_HINT')}</p>
      </div>

      <div className="max-w-xs">
        <EnumSelect<PromptCategory>
          label={t('EDITOR.CATEGORY')}
          value={category}
          options={PROMPT_CATEGORIES}
          labelKey={categoryLabelKey}
          onChange={onCategoryChange}
          isDisabled={isDisabled}
        />
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <CheckboxGroup
          label={t('EDITOR.INPUT_MODALITIES')}
          // The primitive hands back `string[]`; narrow through the option list so a
          // value outside the union can never reach the draft.
          value={modalityIo.input}
          onChange={(values) =>
            onModalityIoChange({
              ...modalityIo,
              input: INPUT_MODALITIES.filter((modality) => values.includes(modality)),
            })
          }
          isDisabled={isDisabled}
        >
          {INPUT_MODALITIES.map((modality: InputModality) => (
            <Checkbox key={modality} value={modality}>
              {t(inputModalityLabelKey(modality))}
            </Checkbox>
          ))}
        </CheckboxGroup>

        <CheckboxGroup
          label={t('EDITOR.OUTPUT_MODALITIES')}
          value={modalityIo.output}
          onChange={(values) =>
            onModalityIoChange({
              ...modalityIo,
              output: OUTPUT_MODALITIES.filter((modality) => values.includes(modality)),
            })
          }
          isDisabled={isDisabled}
        >
          {OUTPUT_MODALITIES.map((modality: OutputModality) => (
            <Checkbox key={modality} value={modality}>
              {t(outputModalityLabelKey(modality))}
            </Checkbox>
          ))}
        </CheckboxGroup>
      </div>

      {/* Derived capabilities only — category and modalities are the controls above,
          so repeating them as chips would just be a second, laggier copy. */}
      <div className="space-y-1 border-t border-border pt-3">
        <span className="text-xs text-text-secondary">{t('EDITOR.DERIVED_CAPABILITIES')}</span>
        <p className="text-xs text-text-secondary">{t('EDITOR.DERIVED_CAPABILITIES_HINT')}</p>
        <div className="flex flex-wrap gap-1 pt-1">
          {CAPABILITY_FACETS.map((facet: CapabilityFacet) => (
            <Chip
              key={facet}
              size="sm"
              className={
                capabilityRequirements[facet]
                  ? 'bg-status-info-bg text-status-info-text'
                  : 'bg-surface text-text-secondary opacity-60'
              }
            >
              {t(capabilityLabelKey(facet))}
            </Chip>
          ))}
        </div>
      </div>
    </div>
  );
}
