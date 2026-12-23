/**
 * The shell's top bar, drawn after the launcher mock-up (`spaces-launcher-mockup.png`):
 *
 * - left: the Media Lake brand (mark and name side by side, a link to the launcher), then
 *   "/ <tenant name>" (the tenant switcher, in the same look, for a user with more than one
 *   tenant), then the Spaces button. The launcher draws no Spaces button: the brand links there;
 * - a centre slot a Space fills through `TopBarSlot`;
 * - right: Help, notifications and the profile pill (avatar, name, arrow).
 *
 * Narrow bars give way so a Space's own controls in the centre slot keep their room: the tenant
 * name, the switcher and the profile's name show from `xl` (1280 px) up, the product name from
 * `sm` (640 px) up. The profile menu lists the tenants where the switcher is hidden.
 * The bar has no background, border or shadow on every page; it sits in the flow above the area,
 * so no content scrolls under it.
 *
 * Shown in every frame. Console fills the centre slot with its search and its upload, assistant
 * and Bin buttons; the tenant name, the bell and the profile are the shell's.
 */
import { Link, useLocation } from '@tanstack/react-router';
import { LayoutGrid } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { TopBarSlotOutlet } from '@/shared/components/ui/primitives';
import { BrandMark } from '@/shared/components/ui/BrandMark';
import { useActiveTenant, useMyTenants } from '@/features/config/api/configHooks';
import { TenantSwitcher } from '@/features/config/components/TenantSwitcher';
import { useTenantBranding } from '@/features/config/hooks/useTenantBranding';
import { NotificationBell } from '@/features/notifications/components/NotificationBell';
import { HelpLauncher } from '@/features/onboarding/help/HelpLauncher';
import { ProfileButton } from './ProfileButton';

export const SHELL_TOP_BAR_HEIGHT = 48;

/** The launcher's own address: it needs no Spaces button, the brand links there. */
const LAUNCHER_PATH = /^\/spaces\/?$/i;

export function ShellTopBar() {
  const { t } = useI18n('common');
  // Re-theme to the active tenant's branding on every screen, whether or not the switcher shows.
  useTenantBranding();
  const { data: tenants } = useMyTenants();
  const { data: activeTenant } = useActiveTenant();
  const onLauncher = useLocation({ select: (l) => LAUNCHER_PATH.test(l.pathname) });
  const showsSwitcher = (tenants?.length ?? 0) > 1;
  // Console's old rail brand drew its name from this key; the bar's brand reads the same one.
  const productName = t('APP.TITLE');

  return (
    <header
      data-testid="shell-top-bar"
      style={{ height: SHELL_TOP_BAR_HEIGHT }}
      className="relative z-[15] flex shrink-0 items-center gap-1 border-b border-transparent bg-transparent pl-2 pr-3 sm:gap-2 sm:pl-3"
    >
      {/* Left: the brand, the tenant and the Spaces button; the tenant gives way on a narrow bar.
          On a phone the gaps are 4px, so the centre slot keeps the room a Space needs. */}
      <div className="flex min-w-0 shrink-0 items-center gap-1 sm:gap-2">
        <Link
          to="/spaces"
          aria-label={t('SPACES.HOME_LINK', { name: productName })}
          data-testid="shell-logo"
          className={clsx(
            'group flex min-w-0 shrink-0 items-center gap-2 rounded-md py-1 pr-1 text-text',
            'focus-visible:outline-none focus-visible:ring-2',
            'focus-visible:ring-[var(--color-primary)]'
          )}
        >
          <BrandMark
            className={clsx(
              'h-7 w-7 text-primary transition-all duration-300',
              'group-hover:scale-110 group-hover:drop-shadow-[0_0_10px_var(--color-primary-glow)]'
            )}
          />
          {/* One line only; a longer name is cut with an ellipsis so the brand stays in the bar. */}
          <span
            data-testid="shell-product-name"
            className="hidden max-w-[10rem] truncate text-sm font-semibold leading-tight sm:block"
          >
            {productName}
          </span>
        </Link>
        {showsSwitcher ? (
          <div className="hidden max-w-[16rem] min-w-0 items-center gap-1 xl:flex">
            <span aria-hidden="true" className="text-sm text-text-secondary">
              /
            </span>
            <TenantSwitcher look="bar" />
          </div>
        ) : activeTenant?.name ? (
          <span
            data-testid="shell-tenant-name"
            className="hidden max-w-[16rem] min-w-0 items-center gap-1 text-sm text-text-secondary xl:flex"
          >
            <span aria-hidden="true">/</span>
            <span className="truncate">{activeTenant.name}</span>
          </span>
        ) : null}
        {!onLauncher && (
          <Link
            to="/spaces"
            aria-label={t('SPACES.SPACES_BUTTON')}
            title={t('SPACES.SPACES_BUTTON')}
            className={clsx(
              'inline-flex h-8 w-8 items-center justify-center rounded-md text-text-secondary',
              'hover:text-[var(--color-primary)] focus-visible:outline-none',
              'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
            )}
          >
            <LayoutGrid className="h-4 w-4" aria-hidden="true" />
          </Link>
        )}
      </div>
      {/* The centre slot is a box: it takes the room that is left and clips what a Space puts in
          it sideways, so nothing of it draws over the left or right of the bar. */}
      <TopBarSlotOutlet aria-label={t('SPACES.TOP_BAR_SLOT')} />
      {/* Right: Help, notifications and the profile pill, last. */}
      <div className="flex shrink-0 items-center gap-1">
        <HelpLauncher />
        <NotificationBell />
        <ProfileButton />
      </div>
    </header>
  );
}
