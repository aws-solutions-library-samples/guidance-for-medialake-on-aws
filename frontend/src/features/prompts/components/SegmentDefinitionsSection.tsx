/**
 * Segment definitions — the request a Pegasus time-coded segmentation prompt sends.
 *
 * Stored on the output contract (`enforcementMode: segment_definition_array`), but
 * authored HERE, under the prompt segments: in this mode the definitions are what
 * Pegasus receives, and the segment text above is not sent. Keeping them at the bottom
 * of the Output contract card read as "an output schema" and hid the real prompt behind
 * a toggle and a mode dropdown.
 *
 * Shown only when the prompt produces time-coded segments, collapsed by default, and
 * labelled with the one model that supports it.
 */

import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';

import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';

import type { SegmentTimeSource } from '../types';
import type { EditorOutputContract } from '../utils/editorModel';
import { blankSegmentDefinition, forTimeSource, newContract, newKey } from '../utils/editorModel';
import { EnumSelect } from './EnumSelect';
import { SegmentDefinitionsEditor } from './OutputContractEditor';

const TIME_SOURCES: readonly SegmentTimeSource[] = ['video_model', 'transcript_cues'];
const TIME_SOURCE_LABEL: Record<SegmentTimeSource, string> = {
  video_model: 'EDITOR.TIME_SOURCE_VIDEO',
  transcript_cues: 'EDITOR.TIME_SOURCE_TRANSCRIPT',
};

interface SegmentDefinitionsSectionProps {
  contract: EditorOutputContract | null;
  onChange: (contract: EditorOutputContract | null) => void;
  onJsonValidityChange: (fieldKey: string, isValid: boolean) => void;
  isDisabled?: boolean;
}

export function SegmentDefinitionsSection({
  contract,
  onChange,
  onJsonValidityChange,
  isDisabled = false,
}: SegmentDefinitionsSectionProps) {
  const { t } = useI18n('prompts');
  const [isOpen, setIsOpen] = useState(false);
  const timeSource: SegmentTimeSource =
    contract?.timeSource === 'transcript_cues' ? 'transcript_cues' : 'video_model';
  const inUse =
    contract?.enforcementMode === 'segment_definition_array' ||
    (timeSource === 'transcript_cues' && (contract?.segmentDefinitions.length ?? 0) > 0);
  const definitions = inUse && contract ? contract.segmentDefinitions : [];
  const isVideo = timeSource === 'video_model';

  /** Switch the contract into segmentation, creating it if the prompt has none. */
  const start = () => {
    const base = contract ?? newContract();
    const first = [{ key: newKey('segdef'), value: blankSegmentDefinition() }];
    onChange(forTimeSource({ ...base, segmentDefinitions: first }, 'video_model'));
  };

  /** Back to an ordinary contract: definitions are refused in every other mode. */
  const stop = () => {
    if (!contract) return;
    onChange({
      ...contract,
      enforcementMode: 'native_structured_output',
      timeSource: 'video_model',
      segmentDefinitions: [],
      passCount: 1,
    });
  };

  return (
    <section className="space-y-3" data-testid="segment-definitions-section">
      <button
        type="button"
        className="flex w-full items-start gap-2 text-left"
        aria-expanded={isOpen}
        aria-controls="segment-definitions-body"
        onClick={() => setIsOpen((open) => !open)}
      >
        {isOpen ? (
          <ChevronDown aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-text-secondary" />
        ) : (
          <ChevronRight
            aria-hidden="true"
            className="mt-0.5 h-4 w-4 shrink-0 text-text-secondary"
          />
        )}
        <span>
          <span className="block text-sm font-semibold text-text">
            {t('EDITOR.SEGMENT_DEFINITIONS_SECTION', { count: definitions.length })}
          </span>
          <span className="block text-xs text-text-secondary">
            {t('EDITOR.SEGMENT_DEFINITIONS_SECTION_HINT')}
          </span>
        </span>
      </button>

      {isOpen ? (
        <div id="segment-definitions-body" className="space-y-3 pl-6">
          {inUse && contract ? (
            <>
              <div className="max-w-md space-y-1" data-testid="segment-time-source">
                <EnumSelect<SegmentTimeSource>
                  label={t('EDITOR.TIME_SOURCE')}
                  value={timeSource}
                  options={TIME_SOURCES}
                  labelKey={(value) => TIME_SOURCE_LABEL[value]}
                  onChange={(next) => onChange(forTimeSource(contract, next))}
                  isDisabled={isDisabled}
                />
                <p className="text-xs text-text-secondary">
                  {t(
                    isVideo ? 'EDITOR.TIME_SOURCE_VIDEO_HINT' : 'EDITOR.TIME_SOURCE_TRANSCRIPT_HINT'
                  )}
                </p>
              </div>
              <SegmentDefinitionsEditor
                definitions={definitions}
                // `passCount` is derived, never typed: one pass per definition on video,
                // one call for all of them on a transcript.
                onChange={(segmentDefinitions) =>
                  onChange({
                    ...contract,
                    segmentDefinitions,
                    passCount: isVideo ? Math.max(1, segmentDefinitions.length) : 1,
                  })
                }
                onJsonValidityChange={onJsonValidityChange}
                isDisabled={isDisabled}
                hideHeading
                timeSource={timeSource}
              />
              <p className="text-xs text-text-secondary">
                {isVideo
                  ? t('EDITOR.PASS_COUNT_DERIVED', { count: definitions.length })
                  : t('EDITOR.TRANSCRIPT_RULES_GENERATED')}
              </p>
              <Button variant="ghost" size="sm" onPress={stop} isDisabled={isDisabled}>
                {t('EDITOR.SEGMENT_DEFINITIONS_STOP')}
              </Button>
            </>
          ) : (
            <div className="space-y-2">
              <p className="text-xs text-text-secondary">
                {t('EDITOR.SEGMENT_DEFINITIONS_UNUSED')}
              </p>
              <Button variant="secondary" size="sm" onPress={start} isDisabled={isDisabled}>
                {t('EDITOR.SEGMENT_DEFINITIONS_START')}
              </Button>
            </div>
          )}
        </div>
      ) : null}
    </section>
  );
}
