/**
 * HelpLayout — chapter sidebar + the current page.
 *
 * The chapter list is derived from the bundled markdown (filename order); titles
 * are the pages' own H1s, loaded lazily. Chapters are grouped into PARTS by their
 * `part:` front matter (using / pipelines / admin / reference; a chapter without
 * one is a pipelines chapter, which is what the guide was before it grew). The
 * node reference is one entry that opens its own index rather than 96 rows here.
 */
import { useQuery } from '@tanstack/react-query';
import { Link, Outlet, useLocation, useNavigate, useParams } from '@tanstack/react-router';
import { BookOpen, ClipboardList } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { CHAPTERS, loadPage, splitFrontMatter, titleOf } from '../content';

const PARTS = ['using', 'pipelines', 'admin', 'reference'] as const;
type Part = (typeof PARTS)[number];
const asPart = (v: string | undefined): Part =>
  (PARTS as readonly string[]).includes(v ?? '') ? (v as Part) : 'pipelines';

export function HelpLayout() {
  const { t } = useI18n('help');
  const params = useParams({ strict: false }) as { _splat?: string };
  const pathname = useLocation({ select: (l) => l.pathname });
  const current = pathname.endsWith('/help/setup') ? 'setup' : params._splat || 'index';
  const navigate = useNavigate();
  const { data: titles = {} } = useQuery({
    queryKey: ['help', 'chapter-titles'],
    queryFn: async () =>
      Object.fromEntries(
        await Promise.all(
          CHAPTERS.map(
            async (c) => [c.path, titleOf((await loadPage(c.path)) ?? '') ?? c.path] as const
          )
        )
      ) as Record<string, string>,
    staleTime: Infinity,
  });
  const { data: parts = {} } = useQuery({
    queryKey: ['help', 'chapter-parts'],
    queryFn: async () =>
      Object.fromEntries(
        await Promise.all(
          CHAPTERS.map(
            async (c) =>
              [c.path, splitFrontMatter((await loadPage(c.path)) ?? '').meta.part] as const
          )
        )
      ) as Record<string, string | undefined>,
    staleTime: Infinity,
  });
  const chaptersIn = (part: Part) => CHAPTERS.filter((c) => asPart(parts[c.path]) === part);

  // Depth is the visual hierarchy of the rail: 0 = a top-level entry, 1 = a chapter
  // under its part heading, 2 = a page under a chapter (the node reference).
  const linkClass = (active: boolean, depth = 0) =>
    [
      'block rounded py-1.5 text-sm',
      depth === 0 ? 'px-3' : depth === 1 ? 'pl-6 pr-3' : 'pl-9 pr-3',
      active
        ? 'bg-[var(--color-surface-variant)] font-medium text-[var(--color-text)]'
        : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)]',
    ].join(' ');

  return (
    <div className="flex h-full min-h-0">
      <nav
        aria-label={t('SIDEBAR_LABEL')}
        className="hidden w-64 shrink-0 overflow-y-auto border-r border-[var(--color-border)] px-3 py-6 md:block"
      >
        <div className="mb-4 flex items-center gap-2 px-3 text-sm font-semibold">
          <BookOpen className="h-4 w-4" aria-hidden="true" />
          {t('TITLE')}
        </div>
        <ol className="space-y-0.5">
          <li>
            <Link
              to="/help/$"
              params={{ _splat: '' } as never}
              className={linkClass(current === 'index')}
              aria-current={current === 'index' ? 'page' : undefined}
            >
              {t('START_HERE')}
            </Link>
          </li>
          <li>
            <Link
              to={'/help/setup' as '/'}
              className={linkClass(current === 'setup')}
              aria-current={current === 'setup' ? 'page' : undefined}
            >
              <span className="inline-flex items-center gap-1.5">
                <ClipboardList className="h-3.5 w-3.5" aria-hidden="true" />
                {t('SETUP')}
              </span>
            </Link>
          </li>
        </ol>
        {PARTS.map((part) => {
          const chapters = chaptersIn(part);
          if (chapters.length === 0 && part !== 'reference') return null;
          return (
            <div key={part} className="mt-4">
              <h2 className="px-3 pb-1 pt-1 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
                {t(`PARTS.${toKeySegment(part)}`)}
              </h2>
              <ol className="space-y-0.5">
                {chapters.map((c) => (
                  <li key={c.path}>
                    <Link
                      to="/help/$"
                      params={{ _splat: c.path } as never}
                      className={linkClass(current === c.path, 1)}
                      aria-current={current === c.path ? 'page' : undefined}
                    >
                      {titles[c.path] ?? c.path}
                    </Link>
                  </li>
                ))}
                {part === 'reference' && (
                  <li>
                    <Link
                      to="/help/$"
                      params={{ _splat: '10-node-reference/index' } as never}
                      className={linkClass(current.startsWith('10-node-reference'), 1)}
                      aria-current={current.startsWith('10-node-reference') ? 'page' : undefined}
                    >
                      {t('NODE_REFERENCE')}
                    </Link>
                  </li>
                )}
              </ol>
            </div>
          );
        })}
      </nav>
      <div className="min-w-0 flex-1 overflow-y-auto">
        {/* Below md the rail is hidden; a native select keeps every chapter one tap away. */}
        <div className="border-b border-[var(--color-border)] px-4 py-2 md:hidden">
          <label className="sr-only" htmlFor="help-chapter-select">
            {t('SIDEBAR_LABEL')}
          </label>
          <select
            id="help-chapter-select"
            className="w-full rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2 py-1.5 text-sm text-[var(--color-text)]"
            value={current.startsWith('10-node-reference') ? '10-node-reference/index' : current}
            onChange={(e) =>
              e.target.value === 'setup'
                ? void navigate({ to: '/help/setup' as '/' })
                : void navigate({
                    to: '/help/$' as '/',
                    params: { _splat: e.target.value } as never,
                  })
            }
          >
            <option value="index">{t('START_HERE')}</option>
            <option value="setup">{t('SETUP')}</option>
            {CHAPTERS.map((c) => (
              <option key={c.path} value={c.path}>
                {titles[c.path] ?? c.path}
              </option>
            ))}
            <option value="10-node-reference/index">{t('NODE_REFERENCE')}</option>
          </select>
        </div>
        <Outlet />
      </div>
    </div>
  );
}
