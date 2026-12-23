/**
 * NotificationPreferencesCard — personal notification settings.
 *
 * A per-user setting, so it lives on the self-service profile page (`/me`)
 * alongside the other personal cards (QuickSettings, SearchHistory, …) — NOT
 * under tenant Settings, which is for system/tenant/platform config.
 *
 * Lets a user control how notifications reach them:
 * - Real-time delivery (master WebSocket push switch).
 * - Toast popups (master switch).
 * - Per-type: whether the type is delivered at all, and whether it may toast.
 *
 * Reads via useNotificationPreferences and writes via useUpdatePreferences
 * (partial PATCH, optimistic through the mutation's cache update).
 */

import { useMemo } from 'react';
import { motion } from 'framer-motion';
import { Bell } from 'lucide-react';
import clsx from 'clsx';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';
import { Switch } from '@/shared/components/ui/primitives/Switch';
import { useNotificationPreferences } from '../api/queries';
import { useUpdatePreferences } from '../api/mutations';
import type { NotificationType } from '../types';

/** Types a user can meaningfully tune (ephemeral job progress is excluded).
 *  ``labelKey`` is a PREFERENCES.CARD.* i18n key. */
const TUNABLE_TYPES: { type: NotificationType; labelKey: string }[] = [
  { type: 'job_completed', labelKey: 'PREFERENCES.CARD.TYPE_JOB_COMPLETED' },
  { type: 'job_failed', labelKey: 'PREFERENCES.CARD.TYPE_JOB_FAILED' },
  { type: 'comment_added', labelKey: 'PREFERENCES.CARD.TYPE_COMMENT_ADDED' },
  { type: 'comment_mention', labelKey: 'PREFERENCES.CARD.TYPE_COMMENT_MENTION' },
  { type: 'approval_requested', labelKey: 'PREFERENCES.CARD.TYPE_APPROVAL_REQUESTED' },
  { type: 'approval_granted', labelKey: 'PREFERENCES.CARD.TYPE_APPROVAL_GRANTED' },
  { type: 'approval_rejected', labelKey: 'PREFERENCES.CARD.TYPE_APPROVAL_REJECTED' },
  { type: 'asset_shared', labelKey: 'PREFERENCES.CARD.TYPE_ASSET_SHARED' },
  { type: 'entity_view_superseded', labelKey: 'PREFERENCES.CARD.TYPE_ENTITY_VIEW_SUPERSEDED' },
  {
    type: 'download_restore_started',
    labelKey: 'PREFERENCES.CARD.TYPE_DOWNLOAD_RESTORE_STARTED',
  },
  { type: 'collection_granted', labelKey: 'PREFERENCES.CARD.TYPE_COLLECTION_GRANTED' },
  {
    type: 'integration_authorization_lost',
    labelKey: 'PREFERENCES.CARD.TYPE_INTEGRATION_AUTHORIZATION_LOST',
  },
  { type: 'pipeline_message', labelKey: 'PREFERENCES.CARD.TYPE_PIPELINE_MESSAGE' },
  { type: 'system_announcement', labelKey: 'PREFERENCES.CARD.TYPE_SYSTEM_ANNOUNCEMENT' },
];

export function NotificationPreferencesCard() {
  const { t } = useI18n('notifications');
  const { data: prefs, isLoading } = useNotificationPreferences();
  const update = useUpdatePreferences();

  const disabledTypes = useMemo(() => new Set(prefs?.disabledTypes ?? []), [prefs?.disabledTypes]);
  const toastDisabledTypes = useMemo(
    () => new Set(prefs?.toastDisabledTypes ?? []),
    [prefs?.toastDisabledTypes]
  );

  const toggleTypeEnabled = (type: NotificationType, enabled: boolean) => {
    const next = new Set(disabledTypes);
    if (enabled) next.delete(type);
    else next.add(type);
    update.mutate({ disabledTypes: [...next] });
  };

  const toggleTypeToast = (type: NotificationType, allowed: boolean) => {
    const next = new Set(toastDisabledTypes);
    if (allowed) next.delete(type);
    else next.add(type);
    update.mutate({ toastDisabledTypes: [...next] });
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className={clsx(surfaceClasses('card'), 'p-6')}
      aria-busy={update.isPending}
    >
      <div className="flex items-center gap-2 mb-4">
        <Bell className="w-5 h-5 text-primary" aria-hidden="true" />
        <h2 className="text-lg font-semibold text-text">{t('PREFERENCES.CARD.TITLE')}</h2>
      </div>

      {isLoading || !prefs ? (
        <div className="text-text-secondary text-sm">{t('PREFERENCES.CARD.LOADING')}</div>
      ) : (
        <div className="space-y-6">
          {/* Master switches */}
          <div className="space-y-3">
            <Switch
              isSelected={prefs.realtimeEnabled}
              onChange={(v) => update.mutate({ realtimeEnabled: v })}
            >
              {t('PREFERENCES.CARD.REALTIME')}
            </Switch>
            <Switch
              isSelected={prefs.toastEnabled}
              onChange={(v) => update.mutate({ toastEnabled: v })}
            >
              {t('PREFERENCES.CARD.TOAST_MASTER')}
            </Switch>
          </div>

          {/* Per-type grid */}
          <div className="space-y-2">
            <p className="text-text-secondary text-sm">{t('PREFERENCES.CARD.PER_TYPE_HELP')}</p>
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-text-secondary">
                  <th className="py-2 font-medium">{t('PREFERENCES.CARD.COL_TYPE')}</th>
                  <th className="py-2 font-medium w-24 text-center">
                    {t('PREFERENCES.CARD.COL_ENABLED')}
                  </th>
                  <th className="py-2 font-medium w-24 text-center">
                    {t('PREFERENCES.CARD.COL_TOAST')}
                  </th>
                </tr>
              </thead>
              <tbody>
                {TUNABLE_TYPES.map(({ type, labelKey }) => {
                  const label = t(labelKey);
                  const enabled = !disabledTypes.has(type);
                  // The toast toggle is available whenever the type is enabled and
                  // the master toast switch is on — every type can be muted from
                  // toast independently of its default routing.
                  const toastTunable = enabled && prefs.toastEnabled;
                  const toastAllowed = toastTunable && !toastDisabledTypes.has(type);
                  return (
                    <tr key={type} className="border-t border-[var(--color-border)]">
                      <td className="py-2 text-text">{label}</td>
                      <td className="py-2 text-center">
                        <Switch
                          aria-label={t('PREFERENCES.CARD.ENABLE_ARIA', { label })}
                          isSelected={enabled}
                          onChange={(v) => toggleTypeEnabled(type, v)}
                        />
                      </td>
                      <td className="py-2 text-center">
                        <Switch
                          aria-label={t('PREFERENCES.CARD.TOAST_ARIA', { label })}
                          isSelected={toastAllowed}
                          isDisabled={!toastTunable}
                          onChange={(v) => toggleTypeToast(type, v)}
                        />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </motion.div>
  );
}
