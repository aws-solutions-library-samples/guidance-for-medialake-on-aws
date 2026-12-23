/**
 * Platform → Release flags.
 *
 * A platform-admin surface for the release flags in the catalog. Reads and WRITES
 * `GET`/`PATCH /config/release-flags` (gated `platform.config:update`). The whole
 * `/platform` subtree is gated by the parent layout's platform-authority guard.
 *
 * One row per catalog flag: its value, default, owner and remove-by date. A stored
 * value can be reset, which removes it so the catalog default applies again. Names and
 * descriptions come from the server and are rendered as text only.
 */

import { createFileRoute } from '@tanstack/react-router';
import { Flag } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Surface, Switch } from '@/shared/components/ui/primitives';
import {
  useReleaseFlagList,
  useUpdateReleaseFlags,
  type ReleaseFlagEntry,
} from '@/features/release-flags';

export const Route = createFileRoute('/_layout/platform/release-flags')({
  component: ReleaseFlagsPage,
});

/** Today as `YYYY-MM-DD`, to compare with a calendar date by plain string order. */
function today(): string {
  return new Date().toISOString().slice(0, 10);
}

function ReleaseFlagsPage() {
  const { t } = useI18n(['settings', 'common']);
  const { data, isLoading, isError } = useReleaseFlagList();
  const update = useUpdateReleaseFlags();

  const flags = data?.flags;
  // A failed read must not render as "every flag is off" with live switches: an admin
  // would be toggling against a state the server never reported. A refetch that fails
  // over stale data is treated the same way.
  const unavailable = isError || !flags;
  const todayIso = today();

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-2" data-onboarding="platform-release-flags">
        <Flag className="w-5 h-5 text-primary" aria-hidden="true" />
        <div>
          <h1 className="text-xl font-semibold text-text">{t('RELEASE_FLAGS.TITLE')}</h1>
          <p className="text-sm text-text-secondary">{t('RELEASE_FLAGS.SUBTITLE')}</p>
        </div>
      </div>

      <Surface variant="card">
        <Surface.Header>
          <h2 className="text-sm font-medium text-text">{t('RELEASE_FLAGS.LIST_TITLE')}</h2>
        </Surface.Header>
        <Surface.Body>
          <p className="text-xs text-text-secondary mb-3">{t('RELEASE_FLAGS.LIST_HELP')}</p>
          {update.isError && (
            // The server puts a flag back when it cannot record the flip, so the switch
            // stays where it was. Say so, or the admin sees a switch that ignores them.
            <p
              role="alert"
              className="mb-3 rounded-md bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text"
            >
              {t('RELEASE_FLAGS.SAVE_ERROR')}
            </p>
          )}
          {isLoading ? (
            <p className="text-sm text-text-secondary">{t('common:STATUS.LOADING')}</p>
          ) : unavailable ? (
            <p className="rounded-md bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text">
              {t('RELEASE_FLAGS.UNAVAILABLE')}
            </p>
          ) : flags.length === 0 ? (
            <p className="text-sm text-text-secondary">{t('RELEASE_FLAGS.EMPTY')}</p>
          ) : (
            <ul className="divide-y divide-border">
              {flags.map((flag) => (
                <FlagRow
                  key={flag.key}
                  flag={flag}
                  todayIso={todayIso}
                  isPending={update.isPending}
                  onSet={(value) => update.mutate({ flags: { [flag.key]: value } })}
                />
              ))}
            </ul>
          )}
        </Surface.Body>
      </Surface>
    </div>
  );
}

interface FlagRowProps {
  flag: ReleaseFlagEntry;
  todayIso: string;
  isPending: boolean;
  /** `true`/`false` stores a value; `null` resets to the catalog default. */
  onSet: (value: boolean | null) => void;
}

function FlagRow({ flag, todayIso, isPending, onSet }: FlagRowProps) {
  const { t } = useI18n(['settings', 'common']);
  const { default: defaultValue, owner, removeBy, description } = flag.metadata;
  const stored = flag.reason === 'STATIC';
  const overdue = removeBy < todayIso;

  return (
    <li aria-label={flag.key} className="space-y-2 py-3">
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          <p className="font-mono text-sm text-text break-all">{flag.key}</p>
          <p className="text-xs text-text-secondary">{description}</p>
        </div>
        <Switch
          isSelected={flag.value}
          isDisabled={isPending}
          onChange={(next) => onSet(next)}
          aria-label={flag.key}
        />
      </div>
      <dl className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-text-secondary">
        <div className="flex gap-1">
          <dt>{t('RELEASE_FLAGS.DEFAULT')}</dt>
          <dd className="text-text">
            {defaultValue ? t('RELEASE_FLAGS.ON') : t('RELEASE_FLAGS.OFF')}
          </dd>
        </div>
        <div className="flex gap-1">
          <dt>{t('RELEASE_FLAGS.OWNER')}</dt>
          <dd className="text-text">{owner}</dd>
        </div>
        <div className="flex items-center gap-1">
          <dt>{t('RELEASE_FLAGS.REMOVE_BY')}</dt>
          <dd className="text-text">{removeBy}</dd>
          {overdue && <Badge variant="danger">{t('RELEASE_FLAGS.OVERDUE')}</Badge>}
        </div>
        <div className="flex gap-1">
          <dt>{t('RELEASE_FLAGS.VALUE_SOURCE')}</dt>
          <dd className="text-text">
            {stored ? t('RELEASE_FLAGS.SOURCE_STORED') : t('RELEASE_FLAGS.SOURCE_DEFAULT')}
          </dd>
        </div>
      </dl>
      {stored && (
        <Button
          variant="ghost"
          size="sm"
          isDisabled={isPending}
          onPress={() => onSet(null)}
          aria-label={`${t('RELEASE_FLAGS.RESET')}: ${flag.key}`}
        >
          {t('RELEASE_FLAGS.RESET')}
        </Button>
      )}
    </li>
  );
}
