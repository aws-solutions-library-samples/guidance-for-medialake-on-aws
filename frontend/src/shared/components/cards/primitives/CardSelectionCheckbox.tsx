/**
 * CardSelectionCheckbox — global-selection checkbox (top-left, over media).
 *
 * Appears on hover/focus or while selected. The WRAPPER stops pointer/press
 * events explicitly: RAC's Checkbox handles its own press, but without the
 * stops a click would bubble into CardRoot's usePress and open the card
 * (spec risk #3).
 *
 * Selection state lives in the global selectionStore; this component is
 * controlled by the composer (which reads useIsSelected(id)).
 */

import type { PointerEvent, MouseEvent } from 'react';
import { clsx } from 'clsx';
import { Checkbox } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useCardInteraction } from './CardInteractionContext';

export interface CardSelectionCheckboxProps {
  /** Item name for the accessible label. */
  name: string;
  isSelected: boolean;
  onChange: (isSelected: boolean) => void;
  /** Disable user selection without changing the selected visual state. */
  isDisabled?: boolean;
  className?: string;
}

export function CardSelectionCheckbox({
  name,
  isSelected,
  onChange,
  isDisabled = false,
  className,
}: CardSelectionCheckboxProps) {
  const { t } = useI18n('common');
  const { isHovered, isFocused } = useCardInteraction();
  const visible = isHovered || isFocused || isSelected;

  const stop = (e: PointerEvent | MouseEvent) => {
    e.stopPropagation();
  };

  return (
    <div
      className={clsx(
        'absolute left-2 top-2 z-20',
        'transition-opacity duration-150',
        visible ? 'opacity-100' : 'opacity-0',
        // Keep it reachable by keyboard even when visually hidden.
        'focus-within:opacity-100',
        className
      )}
      data-slot="card-selection-checkbox"
      onPointerDown={stop}
      onPointerUp={stop}
      onClick={stop}
      onMouseDown={stop}
    >
      <Checkbox
        isSelected={isSelected}
        isDisabled={isDisabled}
        onChange={onChange}
        aria-label={t('SELECTION.SELECT_ITEM', { name })}
      />
    </div>
  );
}
