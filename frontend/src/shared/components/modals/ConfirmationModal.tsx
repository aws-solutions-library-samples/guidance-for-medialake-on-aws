/**
 * ConfirmationModal - Generic confirmation dialog component
 *
 * A reusable confirmation modal that can be used for
 * various confirmation scenarios (delete, reset, publish, etc.).
 *
 * For delete-specific usage, prefer DeleteConfirmationModal which provides
 * sensible defaults for delete operations.
 *
 * @example
 * ```tsx
 * <ConfirmationModal
 *   isOpen={isResetModalOpen}
 *   onClose={() => setIsResetModalOpen(false)}
 *   onConfirm={handleReset}
 *   title="Reset Dashboard"
 *   description="This will reset all widgets to their default positions."
 *   confirmLabel="Reset"
 *   variant="warning"
 *   icon={<RefreshIcon className="w-5 h-5" />}
 * />
 * ```
 */

import { Button, Dialog, Spinner } from '@/config/design-system';
import { clsx } from 'clsx';
import type { ReactNode } from 'react';
import { AlertTriangle, Trash2, Info, CheckCircle } from 'lucide-react';
import { useI18n } from '@/i18n';

export type ConfirmationVariant = 'danger' | 'warning' | 'info' | 'success';

export interface ConfirmationModalProps {
  /** Whether the modal is open */
  isOpen: boolean;
  /** Callback when modal is closed (cancel action) */
  onClose: () => void;
  /** Callback when action is confirmed */
  onConfirm: () => void;
  /** Whether the operation is in progress */
  isLoading?: boolean;
  /** Modal title */
  title: string;
  /** Modal description/message */
  description: string;
  /** Optional additional warning text shown in a callout */
  warningText?: string;
  /** Label for the confirm button */
  confirmLabel?: string;
  /** Label for the cancel button */
  cancelLabel?: string;
  /** Visual variant (affects colors and default icon) */
  variant?: ConfirmationVariant;
  /** Custom icon to display (overrides variant default) */
  icon?: ReactNode;
  /** Modal size */
  size?: 'sm' | 'md' | 'lg';
}

/**
 * Default icons for each variant
 */
const variantIcons: Record<ConfirmationVariant, ReactNode> = {
  danger: <Trash2 className="w-5 h-5" />,
  warning: <AlertTriangle className="w-5 h-5" />,
  info: <Info className="w-5 h-5" />,
  success: <CheckCircle className="w-5 h-5" />,
};

/**
 * Variant-specific styling
 */
const variantStyles: Record<
  ConfirmationVariant,
  {
    iconBg: string;
    iconColor: string;
    buttonColor: 'danger' | 'warning' | 'primary' | 'success';
    warningBg: string;
    warningBorder: string;
    warningText: string;
    /** Static literal — Tailwind cannot generate `shadow-${variant}/25`. */
    shadowClass: string;
  }
> = {
  danger: {
    iconBg: 'bg-danger/10',
    iconColor: 'text-danger',
    buttonColor: 'danger',
    // Single alpha per token — --color-danger is already mode-aware, so the
    // dark: split double-encoded the mode.
    warningBg: 'bg-danger/10',
    warningBorder: 'border-danger/25',
    warningText: 'text-danger',
    shadowClass: 'shadow-lg shadow-danger/25',
  },
  warning: {
    iconBg: 'bg-warning/10',
    iconColor: 'text-warning',
    buttonColor: 'warning',
    warningBg: 'bg-warning/10',
    warningBorder: 'border-warning/25',
    warningText: 'text-warning',
    shadowClass: 'shadow-lg shadow-warning/25',
  },
  info: {
    iconBg: 'bg-primary/10',
    iconColor: 'text-primary',
    buttonColor: 'primary',
    warningBg: 'bg-primary/10',
    warningBorder: 'border-primary/25',
    warningText: 'text-primary',
    shadowClass: 'shadow-lg shadow-primary/25',
  },
  success: {
    iconBg: 'bg-success/10',
    iconColor: 'text-success',
    buttonColor: 'success',
    warningBg: 'bg-success/10',
    warningBorder: 'border-success/25',
    warningText: 'text-success',
    shadowClass: 'shadow-lg shadow-success/25',
  },
};

/**
 * ConfirmationModal component
 */
export function ConfirmationModal({
  isOpen,
  onClose,
  onConfirm,
  isLoading = false,
  title,
  description,
  warningText,
  confirmLabel,
  cancelLabel,
  variant = 'warning',
  icon,
  size = 'sm',
}: ConfirmationModalProps) {
  const { t } = useI18n(['common']);
  const styles = variantStyles[variant];
  const displayIcon = icon ?? variantIcons[variant];
  const resolvedConfirmLabel = confirmLabel ?? t('ACTIONS.CONFIRM');
  const resolvedCancelLabel = cancelLabel ?? t('ACTIONS.CANCEL');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size={size}>
      {/* Header */}
      <div className="flex items-center gap-3 mb-4">
        <div className={clsx('p-2 rounded-xl', styles.iconBg, styles.iconColor)}>{displayIcon}</div>
        <h2 className="text-xl font-semibold text-text">{title}</h2>
      </div>

      {/* Body */}
      <div className="mb-6">
        <p className="text-sm leading-relaxed text-text-secondary">{description}</p>

        {/* Warning callout (optional) */}
        {warningText && (
          <div
            className={clsx('mt-4 p-3 rounded-xl border', styles.warningBg, styles.warningBorder)}
          >
            <p className={clsx('text-xs', styles.warningText)}>{warningText}</p>
          </div>
        )}
      </div>

      {/* Footer */}
      <div className="flex justify-end gap-2 pt-4">
        <Button
          variant="ghost"
          onPress={onClose}
          isDisabled={isLoading}
          className="text-text-secondary hover:text-text"
        >
          {resolvedCancelLabel}
        </Button>
        <Button
          variant={
            styles.buttonColor === 'danger' || styles.buttonColor === 'warning'
              ? 'danger'
              : 'primary'
          }
          onPress={onConfirm}
          isDisabled={isLoading}
          className={clsx('font-medium', styles.shadowClass)}
        >
          {isLoading ? (
            <>
              <Spinner size="sm" />
              {t('STATUS.PROCESSING')}
            </>
          ) : (
            <>
              {displayIcon}
              {resolvedConfirmLabel}
            </>
          )}
        </Button>
      </div>
    </Dialog>
  );
}

export default ConfirmationModal;
