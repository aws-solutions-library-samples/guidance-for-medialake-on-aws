import { useRouter, type ErrorComponentProps } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { clsx } from 'clsx';
import { logger } from '@/utils/logger';

export function DefaultErrorComponent({ error, reset }: ErrorComponentProps) {
  const { t } = useI18n('common');
  const router = useRouter();

  logger.error('[DefaultErrorComponent] Route error', {
    message: error.message,
  });

  const handleRetry = () => {
    reset();
    router.invalidate();
  };

  return (
    <div className="flex items-center justify-center min-h-[50vh] p-8">
      <div
        className={clsx(
          'max-w-md w-full p-8 rounded-2xl surface-backdrop surface-noise border shadow-lg',
          'bg-[var(--surface-bg)] border-[var(--surface-border)]'
        )}
      >
        <h1 className={clsx('text-2xl font-bold mb-4', 'text-text')}>
          {t('ERRORS.SOMETHING_WENT_WRONG')}
        </h1>
        <p className={clsx('text-sm mb-6', 'text-text-secondary')}>{error.message}</p>
        <button
          onClick={handleRetry}
          className={clsx(
            'w-full px-4 py-2 rounded-lg font-medium transition-all duration-200',
            // Raised tier — opaque object on the glass card (no nested blur).
            'border',
            'bg-[var(--surface-raised-bg)] border-[var(--surface-raised-border)] text-[var(--color-text)]',
            'shadow-[var(--surface-raised-shadow)] hover:shadow-[var(--surface-raised-shadow-hover)]'
          )}
        >
          {t('ACTIONS.TRY_AGAIN')}
        </button>
      </div>
    </div>
  );
}
