import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { clsx } from 'clsx';

export function DefaultNotFoundComponent() {
  const { t } = useI18n('common');

  return (
    <div className="flex items-center justify-center min-h-[50vh] p-8">
      <div
        className={clsx(
          'max-w-md w-full p-8 rounded-2xl surface-backdrop surface-noise border shadow-lg',
          'bg-[var(--surface-bg)] border-[var(--surface-border)]'
        )}
      >
        <h1 className={clsx('text-2xl font-bold mb-4', 'text-text')}>
          {t('ERRORS.PAGE_NOT_FOUND')}
        </h1>
        <p className={clsx('text-sm mb-6', 'text-text-secondary')}>
          {t('ERRORS.PAGE_NOT_FOUND_DESCRIPTION')}
        </p>
        <Link
          to="/"
          className={clsx(
            'block w-full px-4 py-2 rounded-lg font-medium text-center transition-all duration-200',
            // Raised tier — opaque object on the glass card (no nested blur).
            'border',
            'bg-[var(--surface-raised-bg)] border-[var(--surface-raised-border)] text-[var(--color-text)]',
            'shadow-[var(--surface-raised-shadow)] hover:shadow-[var(--surface-raised-shadow-hover)]'
          )}
        >
          {t('ACTIONS.GO_HOME')}
        </Link>
      </div>
    </div>
  );
}
