/**
 * AnnotationToolbar — tool palette driven by viewer capabilities.
 *
 * The toolbar offers tools per asset type WITHOUT branching on the concrete
 * viewer: it reads the active viewer's {@link ViewerCapabilities} and shows the
 * matching tools (video → timecode + frame region + in/out markers; image →
 * rect/circle/arrow/freehand + pin; document → text-highlight + page note).
 * The armed tool + colour live in the workspace store. The
 * toolbar's actions default `subjectKey` to the active subject — that defaulting
 * happens in the workspace when the commit fires; the toolbar only surfaces the
 * active-segment context so the reviewer knows where a new annotation lands.
 */

import { clsx } from 'clsx';
import {
  Circle,
  Clock,
  Highlighter,
  LogIn,
  LogOut,
  MapPin,
  MousePointer2,
  PenLine,
  Square,
  StickyNote,
} from 'lucide-react';
import { Toolbar, ToggleButton, Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { Gated } from '../workspace/Gated';
import type { AnnotationTool } from '../../stores/workspaceStore';
import type { ViewerCapabilities } from '../viewers/types';

interface ToolDef {
  tool: AnnotationTool;
  icon: typeof Square;
  labelKey: string;
  /** Predicate over capabilities deciding whether this tool is offered. */
  when: (c: ViewerCapabilities) => boolean;
}

/** All tools, gated by capability so the toolbar never branches on type. */
const TOOLS: ToolDef[] = [
  { tool: 'pin', icon: MapPin, labelKey: 'WORKSPACE.TOOLS.PIN', when: (c) => c.regionDrawing },
  { tool: 'rect', icon: Square, labelKey: 'WORKSPACE.TOOLS.RECT', when: (c) => c.regionDrawing },
  {
    tool: 'circle',
    icon: Circle,
    labelKey: 'WORKSPACE.TOOLS.CIRCLE',
    when: (c) => c.regionDrawing,
  },
  { tool: 'arrow', icon: PenLine, labelKey: 'WORKSPACE.TOOLS.ARROW', when: (c) => c.regionDrawing },
  {
    tool: 'freehand',
    icon: PenLine,
    labelKey: 'WORKSPACE.TOOLS.FREEHAND',
    when: (c) => c.regionDrawing,
  },
  {
    tool: 'timecode',
    icon: Clock,
    labelKey: 'WORKSPACE.TOOLS.TIMECODE',
    when: (c) => c.timeline,
  },
  {
    tool: 'marker-in',
    icon: LogIn,
    labelKey: 'WORKSPACE.TOOLS.MARKER_IN',
    when: (c) => c.timeline,
  },
  {
    tool: 'marker-out',
    icon: LogOut,
    labelKey: 'WORKSPACE.TOOLS.MARKER_OUT',
    when: (c) => c.timeline,
  },
  {
    tool: 'text-highlight',
    icon: Highlighter,
    labelKey: 'WORKSPACE.TOOLS.TEXT_HIGHLIGHT',
    when: (c) => c.textSelection,
  },
  {
    tool: 'page-note',
    icon: StickyNote,
    labelKey: 'WORKSPACE.TOOLS.PAGE_NOTE',
    when: (c) => c.pages,
  },
];

/** Palette of drawing colours (semantic swatches). */
const COLORS = ['#f43f5e', '#f59e0b', '#10b981', '#3b82f6', '#a855f7'];

interface AnnotationToolbarProps {
  capabilities: ViewerCapabilities | null;
  activeTool: AnnotationTool | null;
  color: string;
  /** Label of the segment new annotations default to, or null. */
  activeSegmentLabel?: string | null;
  disabled?: boolean;
  /** Why the tools are disabled for this caller (shown as a tooltip and text), if they are. */
  disabledReason?: string | null;
  onToolChange: (tool: AnnotationTool | null) => void;
  onColorChange: (color: string) => void;
}

export function AnnotationToolbar({
  capabilities,
  activeTool,
  color,
  activeSegmentLabel,
  disabled = false,
  disabledReason = null,
  onToolChange,
  onColorChange,
}: AnnotationToolbarProps) {
  const { t } = useI18n('review');
  const available = capabilities ? TOOLS.filter((td) => td.when(capabilities)) : [];

  const toolbar = (
    <Toolbar
      aria-label={t('WORKSPACE.TOOLS.ARIA_LABEL')}
      className="flex flex-wrap items-center gap-1"
    >
      {/* Inspect / pan (disarm all tools). */}
      <Tooltip content={t('WORKSPACE.TOOLS.INSPECT')}>
        <ToggleButton
          isSelected={activeTool === null}
          isDisabled={disabled}
          onChange={() => onToolChange(null)}
          aria-label={t('WORKSPACE.TOOLS.INSPECT')}
        >
          <MousePointer2 size={16} />
        </ToggleButton>
      </Tooltip>

      {available.map(({ tool, icon: Icon, labelKey }) => (
        <Tooltip key={tool} content={t(labelKey)}>
          <ToggleButton
            isSelected={activeTool === tool}
            isDisabled={disabled}
            onChange={(selected) => onToolChange(selected ? tool : null)}
            aria-label={t(labelKey)}
          >
            <Icon size={16} />
          </ToggleButton>
        </Tooltip>
      ))}

      <span className="mx-1 h-5 w-px bg-border" aria-hidden />

      {/* Colour swatches. */}
      <div
        className="flex items-center gap-1"
        role="radiogroup"
        aria-label={t('WORKSPACE.TOOLS.COLOR')}
      >
        {COLORS.map((c) => (
          <button
            key={c}
            type="button"
            role="radio"
            aria-checked={color === c}
            aria-label={c}
            disabled={disabled}
            onClick={() => onColorChange(c)}
            className={clsx(
              'h-5 w-5 rounded-full border-2 transition-transform focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2',
              color === c ? 'scale-110 border-text' : 'border-transparent'
            )}
            style={{ backgroundColor: c }}
          />
        ))}
      </div>

      {activeSegmentLabel && (
        <span className="ml-2 text-xs text-text-secondary">
          {t('WORKSPACE.TOOLS.TARGET_SEGMENT', { label: activeSegmentLabel })}
        </span>
      )}
    </Toolbar>
  );

  if (!disabledReason) return toolbar;
  return (
    <div className="flex flex-wrap items-center gap-3">
      <Gated reason={disabledReason}>{toolbar}</Gated>
      <span className="text-xs text-text-secondary" data-testid="annotate-reason">
        {disabledReason}
      </span>
    </div>
  );
}
