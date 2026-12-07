/**
 * WidgetSelector Component
 *
 * Modal for selecting widgets to add to the dashboard.
 */

import { Surface, Dialog } from '@/shared/components/ui/primitives';
import { Plus, CheckCircle } from 'lucide-react';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import {
  widgetTitle as resolveWidgetTitle,
  widgetDescription as resolveWidgetDescription,
} from '../utils/widgetDisplay';
import type { WidgetSelectorProps, WidgetDefinition } from '../types';

export function WidgetSelector({
  isOpen,
  onClose,
  availableWidgets,
  onAddWidget,
}: WidgetSelectorProps) {
  const { t } = useI18n(['dashboard', 'common']);
  return (
    <Dialog isOpen={isOpen} onClose={onClose} aria-label={t('WIDGETS.ADD')}>
      {/* The Dialog primitive owns the padding (p-6); these sections add none. */}
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-1">
          <h2 className="text-lg font-semibold">{t('WIDGETS.ADD')}</h2>
          <p className="text-sm text-text-secondary font-normal">{t('SELECTOR.AVAILABLE')}</p>
        </div>
        <div>
          {availableWidgets.length === 0 ? (
            <div className="text-center py-8">
              <CheckCircle className="w-12 h-12 mx-auto text-success mb-3" />
              <p className="text-text-secondary">{t('SELECTOR.ALL_ADDED')}</p>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {availableWidgets.map((widget) => (
                <WidgetOption
                  key={widget.type}
                  widget={widget}
                  onSelect={() => onAddWidget(widget.type)}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    </Dialog>
  );
}

interface WidgetOptionProps {
  widget: WidgetDefinition;
  onSelect: () => void;
}

function WidgetOption({ widget, onSelect }: WidgetOptionProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const title = resolveWidgetTitle(t, widget.type, widget.title);
  const description = resolveWidgetDescription(t, widget.type, widget.description);
  return (
    <Surface
      variant="card"
      hover
      role="button"
      tabIndex={0}
      aria-label={t('SELECTOR.ADD_WIDGET_LABEL', { title })}
      onClick={onSelect}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onSelect();
        }
      }}
      className="cursor-pointer"
    >
      <Surface.Body className="flex flex-row items-center gap-4 p-4">
        <div
          className={clsx(
            'flex items-center justify-center w-12 h-12 rounded-xl',
            'bg-primary/10 text-primary'
          )}
        >
          <DynamicIcon icon={widget.icon} className="w-6 h-6" />
        </div>
        <div className="flex-1 min-w-0">
          <h3 className="font-medium text-text">{title}</h3>
          <p className="text-sm text-text-secondary truncate">{description}</p>
        </div>
        {/* Decorative affordance only — the whole card is the button (above),
            so this must not be a separate focusable/clickable control. */}
        <span
          aria-hidden="true"
          className="flex-shrink-0 flex items-center justify-center w-8 h-8 rounded-lg text-primary"
        >
          <Plus className="w-5 h-5" />
        </span>
      </Surface.Body>
    </Surface>
  );
}
