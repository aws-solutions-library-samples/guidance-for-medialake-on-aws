/**
 * WidgetContainer Component
 *
 * Wrapper component that provides common functionality for all dashboard widgets.
 * Includes surface styling, header, and expand/collapse support.
 */

import { Surface } from '@/shared/components/ui/primitives';
import { clsx } from 'clsx';
import { WidgetHeader } from './WidgetHeader';
import type { WidgetContainerProps } from '../types';

export function WidgetContainer({
  widgetId,
  title,
  icon,
  children,
  onExpand,
  onRefresh,
  onRemove,
  isLoading = false,
  isExpanded = false,
  isDraggable = true,
  filterSlot,
  className,
}: WidgetContainerProps) {
  const headerDraggable = isDraggable && !isExpanded;
  return (
    <Surface
      variant="card"
      hover
      className={clsx(
        'h-full flex flex-col overflow-hidden group/widget',
        'rounded-xl',
        isExpanded && 'fixed inset-4 z-50',
        className
      )}
      data-widget-id={widgetId}
    >
      {/* Widget Header - draggable area only in edit mode */}
      <WidgetHeader
        title={title}
        icon={icon}
        onExpand={onExpand}
        onRefresh={onRefresh}
        onRemove={onRemove}
        isLoading={isLoading}
        isDraggable={headerDraggable}
        filterSlot={filterSlot}
        className={headerDraggable ? 'widget-drag-handle' : undefined}
      />

      {/* Widget Content — no vertical scroll, always-visible horizontal scrollbar */}
      <Surface.Body
        className={clsx('flex-1 overflow-y-hidden overflow-x-auto p-0', 'widget-scrollbar-visible')}
      >
        {children}
      </Surface.Body>
    </Surface>
  );
}
