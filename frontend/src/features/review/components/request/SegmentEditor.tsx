/**
 * SegmentEditor — optional per-asset segment definition for Request Review.
 * Add up to 20 segments; the input shape adapts to the asset type
 * (time range for video/audio, page range for documents, a region note for
 * images). Client-side validation runs per segment; the parent collects the
 * drafts and converts them on submit.
 */

import { useCallback } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input } from '@/shared/components/ui/primitives';
import { LanePicker } from './LanePicker';
import {
  applyDraftPatch,
  maxSubjectsPerReview,
  newDraftSegment,
  validateDraftSegment,
  type DraftSegment,
  type SegmentMode,
} from './segmentAnchors';

export interface SegmentEditorProps {
  mode: SegmentMode;
  segments: DraftSegment[];
  onChange: (segments: DraftSegment[]) => void;
  /** The reviewed asset; when set (time mode), subjects can be picked from its lanes. */
  assetId?: string;
}

export function SegmentEditor({ mode, segments, onChange, assetId }: SegmentEditorProps) {
  const { t } = useI18n('review');
  const maxSubjects = maxSubjectsPerReview();

  const addSegment = useCallback(() => {
    if (segments.length >= maxSubjects) return;
    onChange([...segments, newDraftSegment(mode)]);
  }, [segments, mode, onChange, maxSubjects]);

  const removeSegment = useCallback(
    (id: string) => {
      onChange(segments.filter((seg) => seg.segmentId !== id));
    },
    [segments, onChange]
  );

  const update = useCallback(
    (id: string, patch: Partial<DraftSegment>) => {
      onChange(segments.map((seg) => (seg.segmentId === id ? applyDraftPatch(seg, patch) : seg)));
    },
    [segments, onChange]
  );

  if (mode === 'unsupported') {
    return (
      <p className="text-xs text-[var(--color-text-secondary)]">
        {t('REQUEST.SEGMENTS.UNSUPPORTED')}
      </p>
    );
  }

  return (
    <div className="space-y-2" data-testid="segment-editor">
      {segments.map((seg) => {
        const errorKey = validateDraftSegment(seg);
        return (
          <div
            key={seg.segmentId}
            className="space-y-2 rounded-lg border border-border bg-surface/60 p-2"
            data-testid="segment-row"
          >
            <div className="flex items-start gap-2">
              <div className="flex-1 space-y-2">
                <Input
                  aria-label={t('REQUEST.SEGMENTS.LABEL')}
                  placeholder={
                    mode === 'region'
                      ? t('REQUEST.SEGMENTS.REGION_NOTE_PLACEHOLDER')
                      : t('REQUEST.SEGMENTS.LABEL_PLACEHOLDER')
                  }
                  value={seg.label}
                  onChange={(value) => update(seg.segmentId, { label: value })}
                />

                {mode === 'time' && (
                  <div className="grid grid-cols-2 gap-2">
                    <Input
                      aria-label={t('REQUEST.SEGMENTS.TIME_START')}
                      placeholder={t('REQUEST.SEGMENTS.TIME_START')}
                      type="number"
                      value={seg.timeStartMs}
                      onChange={(value) => update(seg.segmentId, { timeStartMs: value })}
                    />
                    <Input
                      aria-label={t('REQUEST.SEGMENTS.TIME_END')}
                      placeholder={t('REQUEST.SEGMENTS.TIME_END')}
                      type="number"
                      value={seg.timeEndMs}
                      onChange={(value) => update(seg.segmentId, { timeEndMs: value })}
                    />
                  </div>
                )}

                {mode === 'page' && (
                  <div className="grid grid-cols-2 gap-2">
                    <Input
                      aria-label={t('REQUEST.SEGMENTS.PAGE_START')}
                      placeholder={t('REQUEST.SEGMENTS.PAGE_START')}
                      type="number"
                      value={seg.pageStart}
                      onChange={(value) => update(seg.segmentId, { pageStart: value })}
                    />
                    <Input
                      aria-label={t('REQUEST.SEGMENTS.PAGE_END')}
                      placeholder={t('REQUEST.SEGMENTS.PAGE_END')}
                      type="number"
                      value={seg.pageEnd}
                      onChange={(value) => update(seg.segmentId, { pageEnd: value })}
                    />
                  </div>
                )}
              </div>

              <Button
                variant="ghost"
                size="sm"
                aria-label={t('REQUEST.SEGMENTS.REMOVE')}
                onPress={() => removeSegment(seg.segmentId)}
              >
                <Trash2 className="h-4 w-4 text-danger" aria-hidden="true" />
              </Button>
            </div>

            {seg.provenance && (
              <p
                className="text-[10px] text-[var(--color-text-tertiary)]"
                data-testid="segment-provenance"
              >
                {t('REQUEST.SEGMENTS.PICKED_FROM', {
                  lane: seg.provenance.namespace,
                  version: seg.provenance.version,
                })}
              </p>
            )}

            {errorKey && (
              <p className="text-xs text-danger" data-testid="segment-error">
                {t(`REQUEST.SEGMENTS.ERRORS.${errorKey}` as const)}
              </p>
            )}
          </div>
        );
      })}

      {mode === 'time' && assetId && (
        <LanePicker
          assetId={assetId}
          remaining={maxSubjects - segments.length}
          onPick={(drafts) => onChange([...segments, ...drafts])}
        />
      )}

      <div className="flex items-center justify-between">
        <Button
          variant="ghost"
          size="sm"
          onPress={addSegment}
          isDisabled={segments.length >= maxSubjects}
        >
          <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('REQUEST.SEGMENTS.ADD')}
        </Button>
        <span className="text-xs text-[var(--color-text-secondary)]">
          {t('REQUEST.SEGMENTS.COUNT', {
            count: segments.length,
            max: maxSubjects,
          })}
        </span>
      </div>
    </div>
  );
}
