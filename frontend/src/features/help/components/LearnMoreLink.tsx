/**
 * LearnMoreLink — a contextual pointer into the user guide.
 *
 * Placed next to the things the guide explains (variables, deploy, import) so a
 * first-time user finds the chapter from where the question arises. It opens the
 * guide in a new tab: these links sit inside an unsaved canvas and a deploy
 * confirmation, and the router does not intercept a plain anchor, so an in-tab
 * navigation would throw that work away. A plain anchor (not a router Link) also
 * lets it render anywhere, including dialogs tested without a router.
 */
import { BookOpen } from 'lucide-react';
import { useI18n } from '@/i18n';

export function LearnMoreLink({ chapter, className }: { chapter: string; className?: string }) {
  const { t } = useI18n('help');
  return (
    <a
      href={`/help/${chapter}`}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={t('LEARN_MORE_ARIA')}
      className={[
        'inline-flex items-center gap-1 text-xs text-[var(--color-primary)] underline-offset-2 hover:underline',
        className ?? '',
      ].join(' ')}
    >
      <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
      {t('LEARN_MORE')}
    </a>
  );
}
