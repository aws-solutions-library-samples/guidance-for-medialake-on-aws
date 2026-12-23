/**
 * The shell's two full-area messages: "no access" (an unknown Space, or one the user cannot
 * open) and "no Spaces assigned" (the landing rule's empty result).
 */
import { Link } from '@tanstack/react-router';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

function Message({ title, body, action }: { title: string; body: string; action?: string }) {
  return (
    <div className="flex flex-1 items-center justify-center p-8">
      <div
        role="alert"
        className={clsx(
          'max-w-md w-full p-6 rounded-xl border surface-backdrop',
          'bg-[var(--surface-bg)] border-[var(--surface-border)]'
        )}
      >
        <h1 className="text-lg font-semibold text-text mb-2">{title}</h1>
        <p className="text-sm text-text-secondary">{body}</p>
        {action && (
          <Link
            to="/"
            className="mt-4 inline-block text-sm font-medium text-[var(--color-primary)] hover:underline"
          >
            {action}
          </Link>
        )}
      </div>
    </div>
  );
}

export function SpaceNoAccess() {
  const { t } = useI18n('common');
  return (
    <Message
      title={t('SPACES.NO_ACCESS_TITLE')}
      body={t('SPACES.NO_ACCESS_BODY')}
      action={t('SPACES.GO_BACK')}
    />
  );
}

export function NoSpacesAssigned() {
  const { t } = useI18n('common');
  return <Message title={t('SPACES.EMPTY_TITLE')} body={t('SPACES.EMPTY_BODY')} />;
}

/**
 * Shown above a Space that declares scopes the user lacks: names them and says to ask an
 * administrator. Controls that need them are already hidden by the narrowed ability.
 */
export function SpaceMissingScopesNotice({ scopes }: { scopes: readonly string[] }) {
  const { t } = useI18n('common');
  return (
    <div
      role="status"
      data-testid="space-missing-scopes"
      className="mx-4 mt-3 px-4 py-3 rounded-lg border text-sm bg-[var(--surface-bg)] border-[var(--surface-border)]"
    >
      <p className="font-semibold text-text">{t('SPACES.MISSING_SCOPES_TITLE')}</p>
      <p className="text-text-secondary">
        {t('SPACES.MISSING_SCOPES_BODY', { scopes: scopes.join(', ') })}
      </p>
    </div>
  );
}
