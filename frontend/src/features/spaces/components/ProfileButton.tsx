/**
 * The profile: one pill at the right end of the shell top bar, after the bell (avatar with the
 * user's initials, the user's name, a small arrow), as in the launcher mock-up. Below 1280 px
 * only the avatar shows, so a Space's own controls in the bar's centre slot keep their room.
 * `ShellTopBar` draws it, once, so every screen of the shell has it once.
 *
 * Its menu holds the items the sidebar's profile menu always had (profile page, colour mode,
 * agent-dock toggle, help guide, help tours, log out) and tenant switching. The agent-dock
 * toggle shows only inside Console, where the prompt dock is.
 */
import { Check, ChevronDown } from 'lucide-react';
import {
  BookOpen,
  CircleUser,
  LifeBuoy,
  LogOut,
  Moon,
  Sparkles,
  Sun,
  Building2,
} from 'lucide-react';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  Avatar,
  Button,
  Menu,
  MenuItem,
  MenuSeparator,
  toast,
} from '@/shared/components/ui/primitives';
import { useAuth } from '@/features/auth';
import { useProfile } from '@/features/me';
import { useOnboardingActions } from '@/features/onboarding';
import { useAgentDockToggle } from '@/features/chat/dock/useAgentDockToggle';
import { useActiveTenant, useMyTenants } from '@/features/config/api/configHooks';
import { useTenantSwitch } from '@/features/config/hooks/useTenantSwitch';
import { useColorMode, useThemeActions } from '@/stores/themeStore';
import { getInitials } from '@/shared/utils';
import { frameFor } from '../paths';

export function ProfileButton() {
  const { t } = useI18n(['common', 'navigation', 'chat', 'settings']);
  const navigate = useNavigate();
  const { signOut } = useAuth();
  const { openTours } = useOnboardingActions();
  const { data: profile } = useProfile();
  const colorMode = useColorMode();
  const { toggleColorMode } = useThemeActions();
  const agentDock = useAgentDockToggle();
  const inConsole = useLocation({ select: (l) => frameFor(l.pathname) === 'console' });
  const { data: tenants } = useMyTenants();
  const { data: activeTenant } = useActiveTenant();
  const { switchTenant, isPending } = useTenantSwitch();

  const colorModeLabel =
    colorMode === 'dark'
      ? t('common:NAVIGATION.SWITCH_TO_LIGHT_MODE')
      : t('common:NAVIGATION.SWITCH_TO_DARK_MODE');

  const handleSignOut = async () => {
    await signOut();
    void navigate({ to: '/login' });
  };

  const handleSwitch = async (tenantId: string) => {
    if (tenantId === activeTenant?.tenantId) return;
    try {
      const result = await switchTenant(tenantId);
      toast.success(t('settings:TENANTS.SWITCH_SUCCESS', { tenantName: result?.name ?? tenantId }));
    } catch (error) {
      logger.error('[ProfileButton] Failed to switch tenant', { tenantId, error });
      toast.error(error instanceof Error ? error.message : t('settings:TENANTS.SWITCH_ERROR'));
    }
  };

  const switchable = tenants && tenants.length > 1 ? tenants : [];
  const name = profile?.displayName || profile?.email || '';

  return (
    <div className="relative flex min-w-0 shrink-0" data-testid="profile-button">
      <Menu
        placement="bottom end"
        menuChildren={
          <>
            <MenuItem
              id="profile"
              textValue={t('common:NAVIGATION.PROFILE')}
              onAction={() => void navigate({ to: '/me' })}
            >
              <CircleUser className="w-4 h-4 mr-2" />
              {t('common:NAVIGATION.PROFILE')}
            </MenuItem>
            <MenuItem id="color-mode" textValue={colorModeLabel} onAction={() => toggleColorMode()}>
              {colorMode === 'dark' ? (
                <Sun className="w-4 h-4 mr-2" />
              ) : (
                <Moon className="w-4 h-4 mr-2" />
              )}
              {colorModeLabel}
            </MenuItem>
            {inConsole && (
              <MenuItem
                id="agent-dock"
                textValue={t(agentDock.shown ? 'chat:DOCK.HIDE_ACTION' : 'chat:DOCK.SHOW_ACTION')}
                onAction={agentDock.toggle}
              >
                <Sparkles className="w-4 h-4 mr-2" />
                {t(agentDock.shown ? 'chat:DOCK.HIDE_ACTION' : 'chat:DOCK.SHOW_ACTION')}
              </MenuItem>
            )}
            <MenuItem
              id="help-guide"
              textValue={t('onboarding:MENU.GUIDE_AND_SETUP')}
              onAction={() => void navigate({ to: '/help' })}
            >
              <BookOpen className="w-4 h-4 mr-2" />
              {t('onboarding:MENU.GUIDE_AND_SETUP')}
            </MenuItem>
            <MenuItem id="help-tours" textValue={t('onboarding:MENU.TOURS')} onAction={openTours}>
              <LifeBuoy className="w-4 h-4 mr-2" />
              {t('onboarding:MENU.TOURS')}
            </MenuItem>
            {switchable.length > 0 && <MenuSeparator />}
            {switchable.map((tenant) => (
              <MenuItem
                key={tenant.tenantId}
                id={`tenant:${tenant.tenantId}`}
                textValue={tenant.name}
                isDisabled={isPending || tenant.available === false}
                onAction={() => void handleSwitch(tenant.tenantId)}
              >
                <Building2 className="w-4 h-4 mr-2" />
                <span className="flex-1 truncate">{tenant.name}</span>
                {tenant.tenantId === activeTenant?.tenantId && (
                  <Check
                    className="ml-2 w-4 h-4 text-primary"
                    aria-label={t('settings:TENANTS.ACTIVE')}
                  />
                )}
              </MenuItem>
            ))}
            <MenuSeparator />
            <MenuItem
              id="logout"
              textValue={t('common:NAVIGATION.LOG_OUT')}
              onAction={handleSignOut}
            >
              <LogOut className="w-4 h-4 mr-2" />
              {t('common:NAVIGATION.LOG_OUT')}
            </MenuItem>
          </>
        }
      >
        {/* The pill: 36px tall, so it sits inside the 48px bar with 6px above and below. */}
        <Button
          variant="unstyled"
          className={clsx(
            'flex h-9 min-w-0 max-w-[14rem] items-center gap-2 rounded-full p-1 xl:pr-3',
            'border border-border text-text',
            'transition-colors duration-150 hover:border-[var(--color-primary)]',
            'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary'
          )}
          // The visible name is in the button's name too (label in name).
          aria-label={
            name
              ? `${t('common:ACCESSIBILITY.USER_MENU')}, ${name}`
              : t('common:ACCESSIBILITY.USER_MENU')
          }
          data-onboarding="user-menu"
        >
          <Avatar
            size="sm"
            className="!h-7 !w-7 !text-[0.65rem] !border-0 !bg-primary !text-on-primary"
            aria-hidden="true"
          >
            {profile?.avatarUrl ? <Avatar.Image src={profile.avatarUrl} alt="" /> : null}
            <Avatar.Fallback>
              {profile ? (
                getInitials(profile.displayName, profile.email)
              ) : (
                <CircleUser className="w-5 h-5 text-text-secondary" />
              )}
            </Avatar.Fallback>
          </Avatar>
          <span
            data-testid="profile-name"
            className="hidden min-w-0 truncate text-sm font-medium xl:block"
          >
            {name}
          </span>
          <ChevronDown
            data-testid="profile-arrow"
            className="hidden h-4 w-4 shrink-0 text-text-secondary xl:block"
            aria-hidden="true"
          />
        </Button>
      </Menu>
    </div>
  );
}
