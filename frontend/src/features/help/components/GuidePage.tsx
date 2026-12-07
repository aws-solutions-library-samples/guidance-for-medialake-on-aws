/**
 * GuidePage — renders one page of the user guide at /help/<path>.
 *
 * Markdown via the shared MarkdownBody (react-markdown + remark-gfm, no raw HTML).
 * Relative `.md` links route within /help; `app:` links deep-link into the product;
 * external links open in a new tab. The landing page shows the guide's
 * `verified_commit` / `verified_date` so a reader can see how stale it is.
 */
import { useEffect, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { Spinner } from '@/shared/components/ui/primitives';
import { MarkdownBody } from '@/shared/components/ui/markdown';
import { loadPage, resolveRelative, splitFrontMatter, structurePage } from '../content';
import { Target } from 'lucide-react';

export function GuidePage({ path }: { path: string }) {
  const { t } = useI18n('help');
  const navigate = useNavigate();
  // Bundled content never changes for a build; cache it forever.
  const { data: markdown, isPending } = useQuery({
    queryKey: ['help', 'page', path],
    queryFn: () => loadPage(path),
    staleTime: Infinity,
  });

  const parsed = useMemo(() => {
    if (!markdown) return null;
    const { meta, body } = splitFrontMatter(markdown);
    return { meta, ...structurePage(body) };
  }, [markdown]);

  // The content arrives after the route does, so the router's own hash scroll finds
  // nothing; scroll once the heading exists. Ids come from MarkdownBody's headings.
  const hash = useLocation({ select: (l) => l.hash });
  useEffect(() => {
    if (!parsed || !hash) return;
    document.getElementById(hash)?.scrollIntoView({ block: 'start' });
  }, [parsed, hash]);

  if (isPending) {
    return (
      <div className="flex justify-center py-12">
        <Spinner />
      </div>
    );
  }
  if (!markdown || !parsed) {
    return (
      <div className="py-12 text-center">
        <h1 className="text-xl font-semibold">{t('NOT_FOUND_TITLE')}</h1>
        <p className="mt-2 text-sm text-[var(--color-text-secondary)]">
          {t('NOT_FOUND_BODY', { path })}
        </p>
      </div>
    );
  }

  const { meta, title, goal, sections, body } = parsed;
  const partKey = meta.part ? `PARTS.${toKeySegment(meta.part)}` : null;
  return (
    <article className="mx-auto max-w-3xl px-6 py-8 md:px-10">
      {/* Header: where the page sits, what it is, what it is for. Lifted out of the
          markdown so every chapter opens the same way and the goal reads as a goal. */}
      <header className="mb-8 border-b border-[var(--color-border)] pb-6">
        {partKey && (
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
            {t(partKey)}
          </p>
        )}
        {title && (
          <h1 className="text-3xl font-bold tracking-tight text-[var(--color-text)]">{title}</h1>
        )}
        {goal && (
          <p className="mt-4 flex items-start gap-3 rounded-lg border border-[var(--color-primary)]/30 bg-[var(--color-primary)]/5 px-4 py-3 text-base text-[var(--color-text)]">
            <Target
              className="mt-0.5 h-5 w-5 shrink-0 text-[var(--color-primary)]"
              aria-hidden="true"
            />
            <span>
              <span className="font-semibold">{t('YOU_WANT_TO')}</span> {goal}
            </span>
          </p>
        )}
        {meta.verified_commit && (
          <p className="mt-4 text-xs text-[var(--color-text-secondary)]">
            {t('VERIFIED_AT', { commit: meta.verified_commit, date: meta.verified_date ?? '' })}
          </p>
        )}
      </header>

      {sections.length >= 3 && (
        <nav
          aria-label={t('ON_THIS_PAGE')}
          className="mb-8 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-variant)] px-4 py-3"
        >
          <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
            {t('ON_THIS_PAGE')}
          </p>
          <ol className="columns-1 gap-x-6 text-sm sm:columns-2">
            {sections.map((s) => (
              <li key={s.slug} className="py-0.5">
                <a
                  href={`#${s.slug}`}
                  onClick={(e) => {
                    e.preventDefault();
                    void navigate({
                      to: '/help/$' as '/',
                      params: { _splat: path } as never,
                      hash: s.slug,
                    });
                    document.getElementById(s.slug)?.scrollIntoView({ block: 'start' });
                  }}
                  className="text-[var(--color-primary)] underline-offset-2 hover:underline"
                >
                  {s.text}
                </a>
              </li>
            ))}
          </ol>
        </nav>
      )}

      <MarkdownBody
        className="guide-body"
        onNavigate={(href) => {
          const { path: target, hash } = resolveRelative(path, href);
          void navigate({
            to: '/help/$' as '/',
            params: { _splat: target } as never,
            hash: hash || undefined,
          });
        }}
        onAppLink={(route) => {
          // `app:/help/index#about-this-guide` — the hash travels separately.
          const [to, hash] = route.split('#');
          void navigate({ to: to as '/', hash: hash || undefined });
        }}
      >
        {body}
      </MarkdownBody>
    </article>
  );
}
