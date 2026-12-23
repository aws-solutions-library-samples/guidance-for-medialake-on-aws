/**
 * The library pane — one draggable row per registered widget, grouped under headings, each
 * with a schematic preview and a one-line description.
 *
 * ## Why a preview and a description
 *
 * `relationship-list` and `relationship-table` are different widgets that a label alone does
 * not tell apart. Each row therefore carries a wireframe (`LibraryPreview`, theme tokens
 * only) and one line of copy, both inside the button so the whole card is the drag source and
 * the click target. The preview is `aria-hidden`; the description is part of the row's
 * accessible name.
 *
 * ## The header is not a row
 *
 * The mock lists `▤ Header` first. The header is NOT a section: it is a single object on
 * the definition body, never placed, never counted against the budget, and there is
 * nowhere for a dropped one to go. Offering it would be an affordance whose only
 * possible outcome is a refusal, so it is absent — the canvas still renders the header
 * with select-to-configure chrome, which is how an author reaches it.
 *
 * ## No tab strip
 *
 * The mock draws `Sections | Components`. One of those tabs has nothing behind it in v1
 * (the component catalog IS the section list — twelve keys, eight families), so shipping
 * the strip would ship a dead tab. The heading says what the list is instead.
 *
 * Every item is a keyboard-reachable button as well as a drag source: dnd-kit's
 * `KeyboardSensor` starts a drag from a focused draggable, and pressing the row adds the
 * section at the end of the composition, which is the outcome an author expects from a
 * click and the only one that needs no pointer.
 */

import { useDraggable } from '@dnd-kit/core';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { AUTHORING_GAP_CLASS } from '@/features/entities/view-renderer';
import {
  LIBRARY_GROUPS,
  libraryDragId,
  libraryItemsIn,
  type LibraryItem,
} from '../model/libraryItems';
import { componentLabelKey, libraryDescriptionKey, libraryGroupKey } from '../model/labelKeys';
import { LibraryPreview } from './LibraryPreview';

/** The decorative drag grip. Not copy: never translated, never announced. */
const GRIP_GLYPH = '\u28FF';

/** The blocked reason's id, so every disabled row can point its description at it. */
const LIBRARY_BLOCKED_ID = 'builder-library-blocked';

export interface LibraryPaneProps {
  /** Add at the end — the click path, and the keyboard path. */
  onAdd: (item: LibraryItem) => void;
  /** `false` at the section ceiling: the rows say why rather than failing silently. */
  canAdd: boolean;
  /**
   * Why the rows cannot act, when the reason is not already on screen beside the canvas.
   *
   * The section CEILING needs nothing here: `BudgetIndicator` states it two panes over, in
   * the row above the canvas. PREVIEW does need it, and needed it badly — the preview
   * replaces that readout with its own controls, so an unexplained pane of disabled rows was
   * the entire feedback an author got.
   */
  blockedReason?: string | null;
}

export function LibraryPane({ onAdd, canAdd, blockedReason = null }: LibraryPaneProps) {
  const { t } = useI18n('entities');

  return (
    <aside
      className="flex w-[236px] shrink-0 flex-col border-r border-[var(--surface-border)] surface-backdrop"
      aria-label={t('VIEW_BUILDER.LIBRARY.TITLE')}
      data-testid="builder-library"
    >
      <h2 className="border-b border-[var(--surface-border)] px-3 py-2 text-[10.5px] font-extrabold uppercase tracking-[0.08em] text-text">
        {t('VIEW_BUILDER.LIBRARY.TITLE')}
      </h2>
      <div className="flex-1 space-y-2 overflow-y-auto p-3">
        {/*
          The reason REPLACES the drag hint when there is one: "drag onto the canvas to add
          a section" is not merely unhelpful while the canvas is unmounted, it is false.
        */}
        {blockedReason !== null ? (
          <p
            className="text-micro-1 text-ev-micro-muted"
            id={LIBRARY_BLOCKED_ID}
            role="status"
            data-testid="library-blocked-reason"
          >
            {blockedReason}
          </p>
        ) : (
          <p className="text-micro-1 text-ev-micro-muted">{t('VIEW_BUILDER.LIBRARY.HINT')}</p>
        )}
        {LIBRARY_GROUPS.map((group) => (
          <section
            key={group}
            aria-labelledby={`builder-library-group-${group}`}
            data-testid={`library-group-${group}`}
            className="space-y-1.5"
          >
            <h3
              id={`builder-library-group-${group}`}
              className="pt-1 text-[10px] font-extrabold uppercase tracking-[0.08em] text-text-secondary"
            >
              {t(libraryGroupKey(group))}
            </h3>
            <ul className="space-y-1.5">
              {libraryItemsIn(group).map((item) => (
                <LibraryRow
                  key={item.id}
                  item={item}
                  onAdd={onAdd}
                  canAdd={canAdd}
                  describedBy={blockedReason !== null ? LIBRARY_BLOCKED_ID : undefined}
                />
              ))}
            </ul>
          </section>
        ))}
        <p className={clsx(AUTHORING_GAP_CLASS, 'text-micro-1 text-ev-micro-muted')}>
          {t('VIEW_BUILDER.LIBRARY.TIP')}
        </p>
      </div>
    </aside>
  );
}

function LibraryRow({
  item,
  onAdd,
  canAdd,
  describedBy,
}: {
  item: LibraryItem;
  onAdd: (item: LibraryItem) => void;
  canAdd: boolean;
  describedBy?: string | undefined;
}) {
  const { t } = useI18n('entities');
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, isDragging } = useDraggable({
    id: libraryDragId(item),
    disabled: !canAdd,
  });
  const label = t(componentLabelKey(item.component));

  return (
    /*
      `setNodeRef` on the row, `attributes` and `listeners` on the BUTTON. dnd-kit's
      attributes carry `role="button"` and `tabIndex={0}`, so spreading them on the `<li>`
      destroyed the list semantics and gave every row TWO tab stops that did different
      things — the outer one started a drag, the inner one added the section, and a single
      Space press could plausibly do both.
    */
    <li ref={setNodeRef} className={clsx('rounded-[10px]', isDragging && 'opacity-40')}>
      <button
        ref={setActivatorNodeRef}
        type="button"
        onClick={() => onAdd(item)}
        disabled={!canAdd}
        className={clsx(
          'flex w-full flex-col gap-1.5 rounded-[10px] border px-2 py-1.5 text-left',
          'border-[var(--surface-border)] bg-[var(--surface-bg)] text-xs text-text',
          canAdd
            ? 'cursor-grab hover:border-[var(--ev-selection)]'
            : 'cursor-not-allowed opacity-50'
        )}
        data-testid={`library-item-${item.id}`}
        {...attributes}
        {...listeners}
        /*
          AFTER the spreads, and spread CONDITIONALLY. dnd-kit's `attributes` carry their own
          `aria-describedby` pointing at its drag instructions; an unconditional
          `aria-describedby={undefined}` here would overwrite that with nothing, because a
          later explicit `undefined` still wins a JSX spread. When there is a reason the row
          is disabled, so the drag instructions have nothing left to describe.
        */
        {...(describedBy !== undefined ? { 'aria-describedby': describedBy } : {})}
      >
        <span className="flex w-full items-center gap-2">
          <span
            aria-hidden="true"
            className="flex h-6 w-6 items-center justify-center rounded border border-[var(--surface-border)] text-[11px]"
          >
            {item.glyph}
          </span>
          <span className="flex-1 font-semibold">{label}</span>
          {/*
            The drag grip. `aria-hidden` and decorative — it is not copy, so it is not
            translated; the row's accessible name is the component label beside it.
          */}
          <span aria-hidden="true" className="text-ev-micro-muted">
            {GRIP_GLYPH}
          </span>
        </span>
        <LibraryPreview component={item.component} testId={`library-preview-${item.id}`} />
        <span
          className="block text-micro-1 leading-snug text-ev-micro-muted"
          data-testid={`library-description-${item.id}`}
        >
          {t(libraryDescriptionKey(item.component))}
        </span>
      </button>
    </li>
  );
}
