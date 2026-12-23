/**
 * Feed triage: an example built from the starter. Yes-or-no decisions on fixture posts.
 *
 *   ui      Surface, Badge, Avatar, Button, ButtonGroup: the page and its controls
 *   shell   useSpaceT: the Space's own strings; useSpacePreference: the picks, kept per user
 *
 * The import button is a stub: it says it is not connected and makes no network call.
 * A Space imports only the five entry points, `react` and files in its own folder.
 */
import { useState } from 'react';
import { useSpacePreference, useSpaceT } from '@medialake/spaces-sdk/shell';
import { Avatar, Badge, Button, ButtonGroup, Surface } from '@medialake/spaces-sdk/ui';
import { FIXTURE_POSTS } from './fixtures';

type Decision = 'yes' | 'no';

/** The stored picks, read as untrusted: only a known post with 'yes' or 'no' counts. */
function storedPicks(value: unknown): Record<string, Decision> {
  const out: Record<string, Decision> = {};
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return out;
  for (const post of FIXTURE_POSTS) {
    const decision = (value as Record<string, unknown>)[post.id];
    if (decision === 'yes' || decision === 'no') out[post.id] = decision;
  }
  return out;
}

export default function FeedTriageSpace() {
  const t = useSpaceT();
  const picks = useSpacePreference<unknown>('picks');
  // Picks the user made since the last read. They show at once; the stored copy catches up.
  const [made, setMade] = useState<Record<string, Decision>>({});
  const decisions = { ...storedPicks(picks.value), ...made };
  const [importPressed, setImportPressed] = useState(false);

  const [saveFailed, setSaveFailed] = useState(false);

  const pick = (id: string, decision: Decision) => {
    const next = { ...decisions, [id]: decision };
    setMade((m) => ({ ...m, [id]: decision }));
    setSaveFailed(false);
    picks.set(next).catch(() => setSaveFailed(true));
  };

  const values = Object.values(decisions);
  const yes = values.filter((d) => d === 'yes').length;
  const no = values.filter((d) => d === 'no').length;
  const open = FIXTURE_POSTS.length - yes - no;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
      <Surface variant="card" className="flex flex-col gap-2 p-4">
        <div className="flex items-center gap-2">
          <h1 className="text-lg font-semibold text-[var(--color-text)]">{t('TITLE')}</h1>
          <Badge variant="primary">{t('EXAMPLE')}</Badge>
        </div>
        <p className="text-sm text-[var(--color-text-secondary)]">{t('INTRO')}</p>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" onPress={() => setImportPressed(true)}>
            {t('IMPORT.BUTTON')}
          </Button>
          {importPressed && (
            <p role="status" className="text-xs text-[var(--color-text-secondary)]">
              {t('IMPORT.NOTICE')}
            </p>
          )}
        </div>
        {(saveFailed || picks.isError) && (
          <p role="alert" className="text-xs text-status-error-text">
            {t('PICKS.SAVE_FAILED')}
          </p>
        )}
        <p
          aria-label={t('SUMMARY.LABEL')}
          data-testid="summary"
          className="text-xs text-[var(--color-text-secondary)]"
        >
          {t('SUMMARY.YES')}: {yes} · {t('SUMMARY.NO')}: {no} · {t('SUMMARY.OPEN')}: {open}
        </p>
      </Surface>

      <section aria-label={t('FEED.TITLE')} className="flex flex-col gap-2">
        <h2 className="text-sm font-semibold text-[var(--color-text)]">{t('FEED.TITLE')}</h2>
        {FIXTURE_POSTS.length === 0 && (
          <p className="text-sm text-[var(--color-text-secondary)]">{t('FEED.EMPTY')}</p>
        )}
        <ul className="flex flex-col gap-2">
          {FIXTURE_POSTS.map((post) => {
            const decision = decisions[post.id];
            return (
              <li key={post.id}>
                <Surface variant="card" className="flex items-start gap-3 p-3">
                  <Avatar initials={post.initials} size="md" />
                  <div className="flex min-w-0 flex-1 flex-col gap-1">
                    <span className="text-sm font-medium text-[var(--color-text)]">
                      {post.author}
                    </span>
                    <p className="text-sm text-[var(--color-text)]">{post.text}</p>
                    <Badge
                      variant={decision === 'yes' ? 'success' : decision ? 'danger' : 'default'}
                    >
                      {decision === 'yes'
                        ? t('DECISION.ACCEPTED')
                        : decision === 'no'
                          ? t('DECISION.REJECTED')
                          : t('DECISION.OPEN')}
                    </Badge>
                  </div>
                  <ButtonGroup>
                    <Button
                      size="sm"
                      variant={decision === 'yes' ? 'primary' : 'outline'}
                      aria-label={t('DECISION.YES_FOR', {
                        author: post.author,
                      })}
                      isDisabled={picks.isLoading}
                      aria-pressed={decision === 'yes'}
                      onPress={() => pick(post.id, 'yes')}
                    >
                      {t('DECISION.YES')}
                    </Button>
                    <Button
                      size="sm"
                      variant={decision === 'no' ? 'primary' : 'outline'}
                      aria-label={t('DECISION.NO_FOR', { author: post.author })}
                      isDisabled={picks.isLoading}
                      aria-pressed={decision === 'no'}
                      onPress={() => pick(post.id, 'no')}
                    >
                      {t('DECISION.NO')}
                    </Button>
                  </ButtonGroup>
                </Surface>
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
