/**
 * EmptyState Component
 *
 * Reusable empty state component for widgets with no data.
 */

import { Button } from '@/shared/components/ui/primitives';
import { Inbox } from 'lucide-react';
import { clsx } from 'clsx';
import type { EmptyStateProps } from '../types';

export function EmptyState({ icon, title, description, action, className }: EmptyStateProps) {
  return (
    <div
      className={clsx(
        'flex flex-col items-center justify-center py-8 px-4 text-center',
        'min-h-[120px]',
        className
      )}
    >
      {/* Icon */}
      {icon && <div className="mb-3 text-text-secondary">{icon}</div>}

      {/* Default icon if none provided */}
      {!icon && (
        <div className="mb-3 text-text-secondary">
          <Inbox className="w-12 h-12" />
        </div>
      )}

      {/* Title */}
      <h4 className="text-sm font-medium text-text-secondary mb-1">{title}</h4>

      {/* Description */}
      {description && <p className="text-xs text-text-secondary max-w-[200px]">{description}</p>}

      {/* Action Button */}
      {action && (
        <Button size="sm" variant="primary" onPress={action.onClick} className="mt-4">
          {action.label}
        </Button>
      )}
    </div>
  );
}
