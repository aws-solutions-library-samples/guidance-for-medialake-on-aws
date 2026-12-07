/**
 * CommentsPanel — the inline Comments section plus an "expand" drawer.
 *
 * Renders `CommentsSection` inline (in the narrow right panel) with an expand
 * control; clicking it opens the SAME `CommentsSection` in a right-side drawer
 * at full height for heavy discussions — no duplicate implementation, just more
 * width for indentation and reading. This is the mount point features use.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Dialog } from '@/shared/components/ui/primitives';
import type { Ref } from '@/shared/types/ref';
import type { Comment, SubjectType } from '../types';
import { CommentsSection } from './CommentsSection';

export interface CommentsPanelProps {
  subjectType: SubjectType;
  subjectId: string;
  focusCommentId?: string | null;
  /** The asset segment in focus, offered as the composer's subject. */
  focusedSegment?: Ref | null;
  /** Seek/open the asset at a segment comment's extent. */
  onOpenExtent?: (comment: Comment) => void;
}

export function CommentsPanel({
  subjectType,
  subjectId,
  focusCommentId,
  focusedSegment,
  onOpenExtent,
}: CommentsPanelProps) {
  const { t } = useI18n(['assets']);
  const [expanded, setExpanded] = useState(false);

  return (
    <>
      <CommentsSection
        subjectType={subjectType}
        subjectId={subjectId}
        focusCommentId={focusCommentId}
        onExpand={() => setExpanded(true)}
        focusedSegment={focusedSegment}
        onOpenExtent={onOpenExtent}
      />

      {/*
        Right-side drawer so the expanded view stays on the same side as the
        inline Comments panel. Uses a bounded `size` rather than `size="full"`
        plus a custom width: for drawers the primitive applies `w-full`, which
        competed with a custom width utility and left the panel pinned to the
        left edge. `lg` + `w-full` yields a
        right-anchored drawer bounded by `max-w-lg`.
      */}
      <Dialog
        isOpen={expanded}
        onClose={() => setExpanded(false)}
        placement="right"
        size="lg"
        aria-label={t('DETAIL.COMMENTS.EXPANDED_TITLE')}
      >
        <div className="flex h-full flex-col overflow-y-auto p-4" data-testid="comments-drawer">
          <CommentsSection
            subjectType={subjectType}
            subjectId={subjectId}
            focusCommentId={focusCommentId}
            focusedSegment={focusedSegment}
            onOpenExtent={onOpenExtent}
          />
        </div>
      </Dialog>
    </>
  );
}
