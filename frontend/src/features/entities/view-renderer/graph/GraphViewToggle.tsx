/**
 * The Graph | List segmented control.
 *
 * Two text segments, no icon-only affordance: the two renderings are not self-evident
 * from a glyph, and the segment a screen-reader user needs is the one a glyph would
 * describe worst.
 *
 * A `radiogroup` of real radios (`SegmentedGroup`), which announces "Graph, radio
 * button, 1 of 2, selected" and gives Left/Right traversal within the group. This
 * replaced `Button` + `aria-current`, where the active segment had to render an
 * `sr-only` "selected" because `aria-current` is a navigation-set marker shipping
 * VoiceOver does not surface on a `<button>` — leaving a fill colour as the only
 * difference (WCAG 1.4.1). A radio carries its own state, so the word is now
 * duplication.
 *
 * Its own file because both entity graph surfaces need it — the modal and the inline
 * panel — and a reader who learned the control in one should meet the same control in
 * the other.
 */

import type { GraphViewMode } from '@/shared/components/graph';
import { useI18n } from '@/i18n';
import { Segment, SegmentedGroup } from '@/shared/components/ui/primitives';

export interface GraphViewToggleProps {
  mode: GraphViewMode;
  onMode: (mode: GraphViewMode) => void;
  /**
   * Handle prefix for the group and its two segments.
   *
   * Defaulted to the modal's original ids so its tests keep addressing the same
   * control; the inline panel passes its own, because two surfaces answering to one
   * `data-testid` is how a test starts asserting against whichever happens to mount
   * first.
   */
  testIdPrefix?: string;
}

export function GraphViewToggle({
  mode,
  onMode,
  testIdPrefix = 'graph-view',
}: GraphViewToggleProps) {
  const { t } = useI18n('entities');
  const segments: { value: GraphViewMode; label: string }[] = [
    { value: 'graph', label: t('VIEW_RENDERER.GRAPH_VIEW_GRAPH') },
    { value: 'list', label: t('VIEW_RENDERER.GRAPH_VIEW_LIST') },
  ];
  return (
    <SegmentedGroup
      aria-label={t('VIEW_RENDERER.GRAPH_VIEW_MODE')}
      value={mode}
      onChange={(value) => onMode(value as GraphViewMode)}
      data-testid={`${testIdPrefix}-toggle`}
      data-mode={mode}
    >
      {segments.map((segment) => (
        <Segment
          key={segment.value}
          value={segment.value}
          data-testid={`${testIdPrefix}-${segment.value}`}
          className="h-6 px-2.5 text-micro-1"
        >
          {segment.label}
        </Segment>
      ))}
    </SegmentedGroup>
  );
}
