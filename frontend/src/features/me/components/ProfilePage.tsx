import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, toast } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { AlertTriangle } from 'lucide-react';
import clsx from 'clsx';
import { useProfile, useUpdateProfile, useAccount } from '../api/meHooks';
import {
  useChangePassword,
  changePasswordFailure,
  type ChangePasswordFailure,
} from '../hooks/useChangePassword';
import { ProfileHeader } from './ProfileHeader';
import { SecurityCard } from './SecurityCard';
import { GroupsCard } from './GroupsCard';
import { QuickSettingsCard } from './QuickSettingsCard';
import { OnboardingUserCard } from '@/features/onboarding';
import { MembershipsCard } from './MembershipsCard';
import { SearchHistoryCard } from './SearchHistoryCard';
import { DownloadsCard } from '@/features/downloads';
import { RetrievalsCard } from './RetrievalsCard';
import { NotificationPreferencesCard } from '@/features/notifications/components';
import { ThemeGallery, ThemeProfileEditor, ModeToggles } from '@/features/theme-management';
import type { BuiltInThemeId, CustomThemeProfile } from '@/config/theme-types';
import { useCustomProfiles } from '@/stores/themeStore';
import { InAppLink } from '@/shared/components/navigation';

const PASSWORD_FAILURE_MESSAGE: Record<ChangePasswordFailure, string> = {
  WRONG_CURRENT_PASSWORD: 'PROFILE.PASSWORD_WRONG_CURRENT',
  PASSWORD_POLICY: 'PROFILE.PASSWORD_POLICY',
  TOO_MANY_ATTEMPTS: 'PROFILE.PASSWORD_TOO_MANY_ATTEMPTS',
  FAILED: 'PROFILE.PASSWORD_CHANGE_FAILED',
};

export interface ProfilePageProps {
  /** A download job to highlight (`/me?download={jobId}`, from a notification). */
  focusDownloadId?: string;
}

export function ProfilePage({ focusDownloadId }: ProfilePageProps = {}) {
  const { t } = useI18n('settings');

  const {
    data: profile,
    isLoading: profileLoading,
    error: profileError,
    refetch: refetchProfile,
  } = useProfile();
  const { data: account, isLoading: accountLoading } = useAccount();

  const updateProfile = useUpdateProfile();
  const changePassword = useChangePassword();

  const handleUpdateDisplayName = useCallback(
    (displayName: string) => {
      updateProfile.mutate(
        { displayName },
        {
          onSuccess: () => {
            logger.info('[ProfilePage] Display name updated');
          },
          onError: (error) => {
            logger.error('[ProfilePage] Display name update failed', { error: error.message });
            // A refused name gets the rule, not a generic failure.
            toast.error(
              String(error.code) === 'INVALID_DISPLAY_NAME'
                ? t('PROFILE.DISPLAY_NAME_INVALID')
                : t('ERRORS.GENERIC')
            );
          },
        }
      );
    },
    [updateProfile, t]
  );

  const { mutateAsync: submitPasswordChange } = changePassword;
  const handleChangePassword = useCallback(
    async (data: { currentPassword: string; newPassword: string }): Promise<boolean> => {
      try {
        await submitPasswordChange(data);
        toast.success(t('PROFILE.PASSWORD_CHANGED'));
        logger.info('[ProfilePage] Password changed');
        return true;
      } catch (error) {
        const failure = changePasswordFailure(error);
        toast.error(t(PASSWORD_FAILURE_MESSAGE[failure]));
        logger.warn('[ProfilePage] Password change failed', { failure });
        return false;
      }
    },
    [submitPasswordChange, t]
  );

  // Error state
  if (profileError && !profile) {
    return (
      <div className="flex-1 p-6 xl:p-8">
        <div className={clsx(surfaceClasses('card'), 'p-8 text-center max-w-md mx-auto')}>
          <AlertTriangle className="w-12 h-12 text-warning mx-auto mb-4" />
          <h2 className="text-lg font-semibold text-text mb-2">{t('PROFILE.UNABLE_TO_LOAD')}</h2>
          <p className="text-sm text-text-secondary mb-4">{t('PROFILE.LOAD_ERROR')}</p>
          <Button variant="primary" onPress={() => refetchProfile()}>
            {t('ACTIONS.RETRY')}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex-1 p-6 xl:p-8 overflow-y-auto">
      <h1 className="text-2xl font-bold text-text mb-6">{t('PROFILE.TITLE')}</h1>
      <p className="mb-6">
        <InAppLink href="/me/agents" className="underline">
          {t('PROFILE.AGENTS_LINK', { defaultValue: 'Agents and connections' })}
        </InAppLink>
      </p>

      <ProfileSections
        profile={profile}
        profileLoading={profileLoading}
        account={account}
        accountLoading={accountLoading}
        onUpdateDisplayName={handleUpdateDisplayName}
        isUpdating={updateProfile.isPending}
        onChangePassword={handleChangePassword}
        isChangingPassword={changePassword.isPending}
        focusDownloadId={focusDownloadId}
        t={t}
      />
    </div>
  );
}

/** One page: the profile cards, then appearance. */
function ProfileSections({
  profile,
  profileLoading,
  account,
  accountLoading,
  onUpdateDisplayName,
  isUpdating,
  onChangePassword,
  isChangingPassword,
  focusDownloadId,
  t,
}: {
  profile: ReturnType<typeof useProfile>['data'];
  profileLoading: boolean;
  account: ReturnType<typeof useAccount>['data'];
  accountLoading: boolean;
  onUpdateDisplayName: (name: string) => void;
  isUpdating: boolean;
  onChangePassword: (data: { currentPassword: string; newPassword: string }) => Promise<boolean>;
  isChangingPassword: boolean;
  focusDownloadId?: string;
  t: (key: string) => string;
}) {
  const [editingProfile, setEditingProfile] = useState<{
    profile: CustomThemeProfile | null;
    baseThemeId: BuiltInThemeId;
  } | null>(null);
  const customProfiles = useCustomProfiles();

  return (
    <div className="max-w-6xl">
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6 mt-6">
        <ProfileHeader
          profile={profile}
          isLoading={profileLoading}
          onUpdateDisplayName={onUpdateDisplayName}
          isUpdating={isUpdating}
        />
        <SecurityCard
          account={account}
          isLoading={accountLoading}
          onChangePassword={onChangePassword}
          isChangingPassword={isChangingPassword}
        />
        <div className="space-y-6">
          <GroupsCard profile={profile} isLoading={profileLoading} />
          <MembershipsCard />
        </div>
        <QuickSettingsCard />
        {/* Search history + saved searches (C.8) — per-user state owned by the
            Me service, so it belongs on the profile page next to the other
            self-service cards. */}
        <SearchHistoryCard />
        {/* Recent and active downloads — where every download notification links,
            and where a job stays after its notification is dismissed. */}
        <DownloadsCard focusJobId={focusDownloadId} />
        {/* Retrievals the user asked for (asset storage tiering), beside the downloads
            they often precede. */}
        <RetrievalsCard />
        {/* Personal notification preferences — a per-user setting, so it
            lives here on /me rather than under tenant Settings. */}
        <NotificationPreferencesCard />
        {/* Tours & onboarding prompts — the user's own switch, so it lives on /me. */}
        <OnboardingUserCard />
      </div>

      {/*
        Appearance is a SECTION of the profile page, not a sibling tab: these are
        the same person's own settings, and splitting them made the theme gallery
        a place you had to know to look for. The heading keeps it navigable by
        assistive tech and by eye.
      */}
      <section aria-labelledby="profile-appearance-heading" className="mt-10 space-y-6">
        <h2
          id="profile-appearance-heading"
          className="text-lg font-semibold text-[var(--color-text)]"
        >
          {t('APPEARANCE.TITLE')}
        </h2>

        <div className="py-1">
          <ModeToggles />
        </div>

        {/* Gallery or Editor */}
        {editingProfile ? (
          <ThemeProfileEditor
            profile={editingProfile.profile}
            baseThemeId={editingProfile.baseThemeId}
            onClose={() => setEditingProfile(null)}
          />
        ) : (
          <ThemeGallery
            onEditProfile={(id) => {
              const p = customProfiles.find((cp) => cp.id === id);
              if (p) {
                setEditingProfile({
                  profile: p,
                  baseThemeId: p.baseThemeId,
                });
              }
            }}
            onCreateProfile={(baseId) => {
              setEditingProfile({
                profile: null,
                baseThemeId: baseId,
              });
            }}
          />
        )}
      </section>
    </div>
  );
}
