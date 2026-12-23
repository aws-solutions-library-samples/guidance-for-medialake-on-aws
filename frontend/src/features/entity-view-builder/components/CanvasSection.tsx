/**
 * One section on the canvas: the real renderer, wrapped in authoring chrome.
 *
 * ## The renderer is the real one, and the data is deliberately absent
 *
 * The inner render is `ViewSection` — the same frame a reader gets, resolving through
 * the same registry — with `entityId: ''`. Every section data hook is gated on
 * `entityId !== ''`, so the canvas issues **zero requests** and each data-driven
 * section renders the platform's own designed pending block at the height its renderer
 * reserves. That is WYSIWYG for composition (real frame, real label, real reserved
 * height, real grouping) without fabricating rows, which the interaction spine bans
 * outright. The preview hands the same canvas a sample entity and the blocks fill in.
 *
 * `ViewSection` rather than `LazySection`: the lazy gate would hold sections below the
 * fold as placeholders for a reason that has nothing to do with authoring.
 *
 * ## The controls are a toolbar, and the delete is two steps in place
 *
 * ⣿ move up / move down (the required keyboard equivalent, and the same
 * operation the drag performs), ⧉ duplicate, 👁 hide, 🗑 delete. Delete flips the
 * control into a `Delete?` confirm chip — no modal anywhere in composition — and Esc or
 * moving the selection disarms it.
 */

import { useEffect, useRef } from 'react';
import { useDraggable } from '@dnd-kit/core';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import {
  ViewSection,
  columnCount,
  effectiveSpan,
  type ViewColumns,
  type ViewSectionDefinition,
} from '@/features/entities/view-renderer';
import type { AnchoredFinding } from '../model/findings';
import { isVisible } from '../model/composition';
import { sectionDragId } from '../model/dropTargets';
import { componentLabelKey } from '../model/labelKeys';

/** Decorative, never copy: not translated, and `aria-hidden` at every use site. */
const GRIP_GLYPH = '\u28FF';

export interface CanvasSectionProps {
  section: ViewSectionDefinition;
  /** Index in the definition — what a server finding's `field` path names. */
  index: number;
  selected: boolean;
  /** The column preset of the lane this section sits in: what its span is drawn against. */
  columns: ViewColumns;
  /** Findings anchored to this section, blocking first. */
  findings: AnchoredFinding[];
  /** Whether this section's delete confirm is armed. */
  confirmingDelete: boolean;
  canMoveUp: boolean;
  canMoveDown: boolean;
  onSelect: () => void;
  onMove: (direction: -1 | 1) => void;
  onDuplicate: () => void;
  onToggleVisible: () => void;
  onArmDelete: () => void;
  onConfirmDelete: () => void;
  onCancelDelete: () => void;
}

/** The telemetry identity a canvas render reports under. */
const CANVAS_TELEMETRY = {
  entityId: '',
  entityType: null,
  scope: null,
  version: null,
  // A distinct rung so builder section marks are never mistaken for a reader's.
  rung: 'builder',
} as const;

export function CanvasSection({
  section,
  index,
  selected,
  columns,
  findings,
  confirmingDelete,
  canMoveUp,
  canMoveDown,
  onSelect,
  onMove,
  onDuplicate,
  onToggleVisible,
  onArmDelete,
  onConfirmDelete,
  onCancelDelete,
}: CanvasSectionProps) {
  const { t } = useI18n('entities');
  const hidden = !isVisible(section);
  const width = widthOf(section, columns);
  const blocking = findings.filter((finding) => finding.severity === 'blocking');
  const label = section.label || t(componentLabelKey(section.component));
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, isDragging } = useDraggable({
    id: sectionDragId(section.id),
  });
  const confirmRef = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (confirmingDelete) confirmRef.current?.focus();
  }, [confirmingDelete]);

  return (
    <div
      ref={setNodeRef}
      className={clsx(
        'group/section relative rounded-xl border-[1.5px] border-dashed p-2 transition-colors',
        selected
          ? 'border-[var(--ev-selection)] bg-[color-mix(in_srgb,var(--ev-selection)_5%,transparent)]'
          : 'border-transparent hover:border-[color-mix(in_srgb,var(--ev-selection)_35%,transparent)]',
        blocking.length > 0 && !selected && 'border-status-error-text',
        isDragging && 'opacity-40'
      )}
      data-testid={`canvas-section-${section.id}`}
      data-selected={selected ? 'true' : undefined}
      data-section-index={index}
      // Escape lives on the FRAME, not on the toolbar: arming the confirm unmounts the
      // button that had focus, so a handler on the toolbar would never see the key.
      onKeyDown={(event) => {
        if (event.key === 'Escape' && confirmingDelete) {
          event.stopPropagation();
          onCancelDelete();
        }
      }}
    >
      {/*
        The chip cluster names the component and carries the selection affordance. It is
        a Button rather than a click handler on the frame: the frame contains the real
        renderer, whose own links and buttons must stay reachable, and nesting
        interactive content inside a pressable region would swallow them.
      */}
      <div className="absolute -top-[11px] left-2.5 z-10 flex items-center gap-1">
        <Button
          variant="unstyled"
          onPress={onSelect}
          /*
            Selection is a RING plus `aria-pressed`, not white ink on the accent fill.
            `text-white` is a hardcoded palette colour, and `--ev-selection` is clamped
            for 3:1 NON-TEXT contrast — so text sitting on it has no contrast guarantee
            at all. The ring carries the same meaning against a surface whose contrast
            with `text-text` is guaranteed.
          */
          className={clsx(
            'rounded border bg-[var(--surface-bg)] px-1.5 py-0.5 text-micro-2 font-extrabold uppercase',
            selected
              ? 'border-[var(--ev-selection)] text-text'
              : 'border-[var(--surface-border)] text-ev-micro-muted'
          )}
          aria-pressed={selected}
          data-testid={`canvas-section-chip-${section.id}`}
        >
          {label}
        </Button>
        {/*
          The card's width in the lane it sits in. The canvas draws a card at its column's
          width, not at its span, so without this a designer cannot tell a two-column card
          from a one-column one until the preview. The visible text is short; the sentence is
          for assistive technology and the tooltip.
        */}
        <span
          className="rounded border border-[var(--surface-border)] bg-[var(--surface-bg)] px-1.5 py-0.5 text-micro-2 font-extrabold uppercase text-ev-micro-muted"
          title={widthLabel(t, width, true)}
          data-testid={`canvas-section-width-${section.id}`}
          data-span={width.span}
        >
          <span aria-hidden="true">{widthLabel(t, width, false)}</span>
          <span className="sr-only">{widthLabel(t, width, true)}</span>
        </span>
        {hidden ? (
          <span
            className="rounded border border-[var(--surface-border)] bg-[var(--surface-bg)] px-1.5 py-0.5 text-micro-2 font-extrabold uppercase text-ev-micro-muted"
            data-testid={`canvas-section-hidden-${section.id}`}
          >
            {t('VIEW_BUILDER.SECTION.HIDDEN_CHIP')}
          </span>
        ) : null}
        {blocking.length > 0 ? (
          <span
            className="rounded bg-status-error-bg px-1.5 py-0.5 text-micro-2 font-extrabold uppercase text-status-error-text"
            data-testid={`canvas-section-error-${section.id}`}
          >
            {t('VIEW_BUILDER.SECTION.ISSUE_CHIP', { count: blocking.length })}
          </span>
        ) : null}
      </div>

      {/*
        Controls are always in the DOM and always focusable; they are only faded when the
        section is neither selected nor hovered.
        `opacity` rather than `hidden`: a `display:none` toolbar has no focusable children,
        so `focus-within` can never fire on it and a keyboard user could never reach these
        at all — which is what the first version of this did. `group/section` is on the
        FRAME above, because `group-hover/section:` compiles to a descendant selector and
        a class on a later sibling can never match it.
      */}
      <div
        className={clsx(
          'absolute -top-[11px] right-2.5 z-10 flex items-center gap-1 transition-opacity',
          selected
            ? 'opacity-100'
            : 'opacity-0 group-hover/section:opacity-100 focus-within:opacity-100'
        )}
        role="group"
        aria-label={t('VIEW_BUILDER.SECTION.CONTROLS_LABEL', { label })}
        data-testid={`canvas-section-controls-${section.id}`}
      >
        {confirmingDelete ? (
          <>
            {/*
              Announced and focused, because arming the confirm REPLACES the button that
              had focus. Without the move, focus falls to `<body>`: a keyboard user gets
              no indication that a confirm is armed, cannot reach it, and cannot press
              Escape to dismiss it either. `role="status"` is the announcement; the
              autofocus is what makes the second step reachable at all.
            */}
            <span role="status" className="sr-only">
              {t('VIEW_BUILDER.SECTION.DELETE_ARMED', { label })}
            </span>
            <button
              ref={confirmRef}
              type="button"
              onClick={onConfirmDelete}
              className="rounded bg-status-error-bg px-1.5 py-0.5 text-micro-2 font-extrabold uppercase text-status-error-text"
              data-testid={`canvas-section-confirm-delete-${section.id}`}
            >
              {t('VIEW_BUILDER.SECTION.DELETE_CONFIRM')}
            </button>
            <ControlButton
              label={t('VIEW_BUILDER.SECTION.DELETE_CANCEL')}
              glyph="✕"
              onPress={onCancelDelete}
              testId={`canvas-section-cancel-delete-${section.id}`}
            />
          </>
        ) : (
          <>
            {/*
              The drag grip. dnd-kit's `attributes` and `listeners` go on THIS button
              rather than on the frame: the frame contains the real renderer, and a
              pointer listener there would start a drag from inside a section's own
              content. `setActivatorNodeRef` tells dnd-kit which element the keyboard
              activation belongs to.
            */}
            <button
              ref={setActivatorNodeRef}
              type="button"
              className="cursor-grab rounded border border-[var(--surface-border)] bg-[var(--surface-bg)] px-1 py-0.5 text-[9px] leading-none text-ev-micro-muted hover:text-text"
              aria-label={t('VIEW_BUILDER.SECTION.DRAG_HANDLE', { label })}
              data-testid={`canvas-section-grip-${section.id}`}
              {...attributes}
              {...listeners}
            >
              <span aria-hidden="true">{GRIP_GLYPH}</span>
            </button>
            <ControlButton
              label={t('VIEW_BUILDER.SECTION.MOVE_UP', { label })}
              glyph="↑"
              onPress={() => onMove(-1)}
              disabled={!canMoveUp}
              testId={`canvas-section-move-up-${section.id}`}
            />
            <ControlButton
              label={t('VIEW_BUILDER.SECTION.MOVE_DOWN', { label })}
              glyph="↓"
              onPress={() => onMove(1)}
              disabled={!canMoveDown}
              testId={`canvas-section-move-down-${section.id}`}
            />
            <ControlButton
              label={t('VIEW_BUILDER.SECTION.DUPLICATE', { label })}
              glyph="⧉"
              onPress={onDuplicate}
              testId={`canvas-section-duplicate-${section.id}`}
            />
            <ControlButton
              label={
                hidden
                  ? t('VIEW_BUILDER.SECTION.SHOW', { label })
                  : t('VIEW_BUILDER.SECTION.HIDE', { label })
              }
              glyph={hidden ? '◌' : '👁'}
              onPress={onToggleVisible}
              testId={`canvas-section-visibility-${section.id}`}
            />
            <ControlButton
              label={t('VIEW_BUILDER.SECTION.DELETE', { label })}
              glyph="🗑"
              onPress={onArmDelete}
              testId={`canvas-section-delete-${section.id}`}
            />
          </>
        )}
      </div>

      {/*
        A hidden section is dimmed AND says so in the chip above — the dim alone is a
        style-only marking, which no assistive technology conveys.
      */}
      <div className={clsx(hidden && 'opacity-50')}>
        <ViewSection section={section} entityId="" telemetry={CANVAS_TELEMETRY} />
      </div>
    </div>
  );
}

interface SectionWidth {
  /** The span the section is drawn at: its stated span, clamped to the lane's columns. */
  span: number;
  /** It takes every column of its lane (including a one-column lane). */
  full: boolean;
}

/** How wide a section is in its lane, as the page will draw it. */
function widthOf(section: ViewSectionDefinition, columns: ViewColumns): SectionWidth {
  const span = effectiveSpan(section, columns);
  return { span, full: span >= columnCount(columns) };
}

type Translate = (key: string, options?: Record<string, unknown>) => string;

/** The badge text; `spoken` is the sentence a screen reader gets. Literal keys, for the i18n check. */
function widthLabel(t: Translate, width: SectionWidth, spoken: boolean): string {
  if (width.full) {
    return spoken
      ? t('VIEW_BUILDER.SECTION.WIDTH_FULL_SPOKEN')
      : t('VIEW_BUILDER.SECTION.WIDTH_FULL');
  }
  return spoken
    ? t('VIEW_BUILDER.SECTION.WIDTH_COLUMNS_SPOKEN', { count: width.span })
    : t('VIEW_BUILDER.SECTION.WIDTH_COLUMNS', { count: width.span });
}

interface ControlButtonProps {
  label: string;
  glyph: string;
  onPress: () => void;
  disabled?: boolean;
  testId: string;
}

/**
 * One 20×20 control.
 *
 * The size is an inline `style`, not a class: `Button` composes with `clsx` rather than
 * tailwind-merge, so a `p-0` in `className` does not replace the variant's `px-3 py-1.5`
 * and the glyph collapses to a sliver (a deploy defect).
 * Inline style is the established workaround until that primitive is fixed.
 */
function ControlButton({ label, glyph, onPress, disabled, testId }: ControlButtonProps) {
  return (
    <Button
      variant="unstyled"
      onPress={onPress}
      isDisabled={disabled}
      aria-label={label}
      data-testid={testId}
      className={clsx(
        'flex items-center justify-center rounded border text-[10px]',
        'border-[var(--surface-border)] bg-[var(--surface-bg)] text-text-secondary',
        disabled ? 'opacity-40' : 'hover:text-text'
      )}
      style={{ width: 20, height: 20, padding: 0 }}
    >
      <span aria-hidden="true">{glyph}</span>
    </Button>
  );
}
