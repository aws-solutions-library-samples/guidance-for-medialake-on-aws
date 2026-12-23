/**
 * Rows of the one sessions list, drawn for the launcher and for "All sessions". A row opens its
 * address as saved (a place: path and query; a chat: its chat address) and makes its Space the
 * last-used one. The launcher never runs a Space's code to draw a row: names, icons and colours
 * come from manifests only.
 */
import { useQueries, useQueryClient } from '@tanstack/react-query';
import { useRouter } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { getChatState } from '@/features/chat/store/chatStore';
import { rememberLastSpace } from '../preferences';
import { spaceRegistry } from '../registry';
import { shortTime } from '../launcherTime';
import type { SessionRow } from '../sessions';
import { LauncherSessionRow } from './LauncherSessionRow';
import { SpaceIcon } from './SpaceIcon';

export function SessionRows({ rows, now }: { rows: readonly SessionRow[]; now: number }) {
  const { t, currentLanguage } = useI18n('common');
  const queryClient = useQueryClient();
  const router = useRouter();
  const ids = [...new Set(rows.map((row) => row.spaceId))];
  const manifests = useQueries({
    queries: ids.map((id) => ({
      queryKey: ['space-manifest', id],
      queryFn: () => spaceRegistry.manifest(id),
      staleTime: Infinity,
    })),
  });
  const manifestOf = (id: string) => manifests[ids.indexOf(id)]?.data;

  const open = (row: SessionRow) => {
    // A row is a resume: it keeps the conversation it had, whatever tile was pressed before.
    getChatState().actions.clearLaunch();
    rememberLastSpace(queryClient, row.spaceId);
    router.history.push(row.href);
  };

  return (
    <>
      {rows.map((row) => {
        const manifest = manifestOf(row.spaceId);
        const spaceName = manifest?.name ?? row.spaceId;
        let title: string;
        let detail: string;
        if (row.kind === 'chat') {
          const { chat } = row;
          title = chat.title || t('SPACES.SESSION_UNTITLED');
          const preview = chat.preview?.replace(/\s+/g, ' ').trim();
          if (preview)
            detail = t('SPACES.SESSION_META_PREVIEW', { space: spaceName, text: preview });
          else if ((chat.messageCount ?? 0) > 0) {
            detail = t('SPACES.SESSION_META_COUNT', { space: spaceName, count: chat.messageCount });
          } else detail = t('SPACES.SESSION_META_PLAIN', { space: spaceName });
        } else {
          title = row.place.title || spaceName;
          detail = t('SPACES.SESSION_META_PLAIN', { space: spaceName });
        }
        return (
          <LauncherSessionRow
            key={row.key}
            title={title}
            detail={detail}
            time={shortTime(now, row.at, currentLanguage)}
            accent={manifest?.accent ?? 'slate'}
            icon={<SpaceIcon name={manifest?.icon ?? 'LayoutGrid'} />}
            onPress={() => open(row)}
          />
        );
      })}
    </>
  );
}
