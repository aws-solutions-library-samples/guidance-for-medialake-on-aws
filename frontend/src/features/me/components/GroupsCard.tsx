import { motion } from 'framer-motion';
import clsx from 'clsx';
import { Users, ShieldCheck } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Chip, Skeleton } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import type { MeProfile } from '../types/me.types';

interface GroupsCardProps {
  profile: MeProfile | undefined;
  isLoading: boolean;
}

export function GroupsCard({ profile, isLoading }: GroupsCardProps) {
  const { t } = useI18n('settings');

  if (isLoading) {
    return (
      <div
        className={clsx(surfaceClasses('card'), 'p-6')}
        role="region"
        aria-label={t('PROFILE.TEAMS_SECTION')}
      >
        <Skeleton className="w-32 h-6 rounded-lg mb-4" />
        <div className="space-y-2">
          <Skeleton className="w-full h-8 rounded-lg" />
          <Skeleton className="w-full h-8 rounded-lg" />
        </div>
      </div>
    );
  }

  const groups = profile?.groups ?? [];

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3, delay: 0.2 }}
      className={clsx(surfaceClasses('card'), 'p-6')}
      role="region"
      aria-label={t('PROFILE.TEAMS_SECTION')}
    >
      {/* Groups */}
      <div className="mb-6">
        <div className="flex items-center gap-2 mb-1">
          <Users className="w-5 h-5 text-primary" />
          <h2 className="text-lg font-semibold text-text">{t('PROFILE.TEAMS')}</h2>
        </div>
        <p className="text-sm text-text-secondary mb-3">{t('PROFILE.TEAMS_DESC')}</p>

        {groups.length > 0 ? (
          <div className="flex flex-wrap gap-2">
            {groups.map((group) => (
              <Chip key={group.id} size="sm" color="accent">
                {group.name}
              </Chip>
            ))}
          </div>
        ) : (
          <div className="text-sm text-text-secondary py-3">
            <p>{t('PROFILE.NO_GROUP_MEMBERSHIPS')}</p>
            <p className="mt-1 text-xs">{t('PROFILE.CONTACT_ADMIN_FOR_GROUPS')}</p>
          </div>
        )}
      </div>

      {/* Permission Sets */}
      <div>
        <div className="flex items-center gap-2 mb-1">
          <ShieldCheck className="w-5 h-5 text-primary" />
          <h3 className="text-base font-semibold text-text">{t('PROFILE.PERMISSION_SETS')}</h3>
        </div>
        <p className="text-sm text-text-secondary mb-3">{t('PROFILE.PERMISSION_SETS_DESC')}</p>

        {groups.length > 0 ? (
          <div className="space-y-2">
            {groups.map((group) => (
              <div
                key={group.id}
                className="flex items-center justify-between py-2 px-3 rounded-lg bg-surface/30"
              >
                <span className="text-sm text-text">{group.name}</span>
                <span className="text-xs text-text-secondary">
                  {t('PROFILE.VIA_GROUP', { group: group.name })}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <div className="text-sm text-text-secondary py-3">
            <p>{t('PROFILE.NO_PERMISSION_SETS')}</p>
            <p className="mt-1 text-xs">{t('PROFILE.PERMISSION_SETS_INHERITED')}</p>
          </div>
        )}
      </div>
    </motion.div>
  );
}
