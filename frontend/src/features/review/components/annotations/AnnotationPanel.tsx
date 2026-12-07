/**
 * AnnotationPanel — the annotation list for the active revision cycle.
 *
 * Lists current-cycle annotations (each an {@link AnnotationCard}) and, when a
 * timeline/page tool is armed, offers a quick "add note here" affordance that
 * commits a positional annotation at the current playback position / page. The
 * panel does NOT branch on asset type: it takes the active viewer's
 * capabilities + handle and reads position from them.
 */

import { useMemo } from 'react';
import { MessageSquarePlus } from 'lucide-react';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { Annotation } from '../../types/review';
import { AnnotationCard } from './AnnotationCard';

interface AnnotationPanelProps {
  reviewId: string;
  revisionCycle: number;
  currentUserId: string;
  participants: string[];
  annotations: Annotation[];
  isLoading?: boolean;
  frozen?: boolean;
  selectedId?: string | null;
  onSelect?: (annotationId: string) => void;
  /** Add a timecode/page note at the current viewer position. */
  onAddPositional?: () => void;
  /** Whether the active viewer supports a positional quick-add (timeline/pages). */
  canAddPositional?: boolean;
}

export function AnnotationPanel({
  reviewId,
  revisionCycle,
  currentUserId,
  participants,
  annotations,
  isLoading = false,
  frozen = false,
  selectedId,
  onSelect,
  onAddPositional,
  canAddPositional = false,
}: AnnotationPanelProps) {
  const { t } = useI18n('review');

  const { current, prior } = useMemo(() => {
    const cur: Annotation[] = [];
    const old: Annotation[] = [];
    for (const a of annotations) {
      if (a.revisionCycle === revisionCycle) cur.push(a);
      else old.push(a);
    }
    return { current: cur, prior: old };
  }, [annotations, revisionCycle]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-border px-3 py-2">
        <h3 className="text-sm font-semibold text-text">{t('WORKSPACE.ANNOTATIONS.TITLE')}</h3>
        {canAddPositional && !frozen && (
          <Button variant="ghost" size="sm" onPress={onAddPositional}>
            <MessageSquarePlus size={14} />
            {t('WORKSPACE.ANNOTATIONS.ADD_HERE')}
          </Button>
        )}
      </div>

      <div className="flex-1 space-y-2 overflow-auto p-3">
        {isLoading ? (
          <div className="flex justify-center py-8" role="status">
            <Spinner size="md" />
            <span className="sr-only">{t('WORKSPACE.ANNOTATIONS.LOADING')}</span>
          </div>
        ) : current.length === 0 && prior.length === 0 ? (
          <p className="py-8 text-center text-sm text-text-secondary">
            {t('WORKSPACE.ANNOTATIONS.EMPTY')}
          </p>
        ) : (
          <>
            {current.map((a) => (
              <AnnotationCard
                key={a.annotationId}
                reviewId={reviewId}
                annotation={a}
                revisionCycle={revisionCycle}
                currentUserId={currentUserId}
                participants={participants}
                frozen={frozen}
                selected={a.annotationId === selectedId}
                onSelect={() => onSelect?.(a.annotationId)}
              />
            ))}

            {prior.length > 0 && (
              <div className="pt-2">
                <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-text-secondary">
                  {t('WORKSPACE.ANNOTATIONS.PRIOR_CYCLE_SECTION')}
                </p>
                {prior.map((a) => (
                  <AnnotationCard
                    key={a.annotationId}
                    reviewId={reviewId}
                    annotation={a}
                    revisionCycle={revisionCycle}
                    currentUserId={currentUserId}
                    participants={participants}
                    priorCycle
                    frozen
                    selected={a.annotationId === selectedId}
                    onSelect={() => onSelect?.(a.annotationId)}
                  />
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
