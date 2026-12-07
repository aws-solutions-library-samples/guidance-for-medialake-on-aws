/**
 * DashboardControlBar Component
 *
 * Complete control bar with:
 * - Switcher dropdown
 * - Tier badge
 * - Customize/Done toggle
 * - Add Widget + Reset to standard (in edit mode)
 * - Save indicator
 * - Admin menu
 * - Enforcement UX: zero chrome when customization disallowed
 */

import { useState, useCallback } from 'react';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { Plus, RefreshCw, Settings, TriangleAlert } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import {
  useDashboardActions,
  useIsEditMode,
  useSaveStatus,
  useIsWidgetSelectorOpen,
} from '../store/dashboardStore';
import { useDashboardLayout } from '../hooks/useDashboardLayout';
import type { WidgetType } from '../types';
import { useAutoSaveDashboard } from '../hooks/useAutoSaveDashboard';
import { useResetDashboard, useActiveDashboard } from '../api';
import { WidgetSelector } from './WidgetSelector';
import { DashboardSwitcher } from './DashboardSwitcher';
import { AdminMenu } from './AdminMenu';
import { SaveIndicator } from './SaveIndicator';
import { UpdateBanner } from './UpdateBanner';

interface DashboardControlBarProps {
  className?: string;
}

export function DashboardControlBar({ className }: DashboardControlBarProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const [isResetModalOpen, setIsResetModalOpen] = useState(false);
  const [unsavedWarningShown, setUnsavedWarningShown] = useState(false);

  const isEditMode = useIsEditMode();
  const isWidgetSelectorOpen = useIsWidgetSelectorOpen();
  const saveStatus = useSaveStatus();
  const actions = useDashboardActions();
  const { availableWidgets, addWidget } = useDashboardLayout();
  const { data: activeDashboard } = useActiveDashboard();
  const resetDashboard = useResetDashboard();
  const { retry } = useAutoSaveDashboard();

  const handleCustomize = useCallback(() => {
    if (!activeDashboard) return;
    actions.enterEditMode({
      dashboardId: activeDashboard.dashboardId,
      widgets: activeDashboard.widgets.map(
        (w: { id: string; type: string; config?: Record<string, unknown> }) => ({
          id: w.id,
          type: w.type as WidgetType,
          config: w.config,
        })
      ),
      layouts: activeDashboard.layouts,
      version: activeDashboard.version,
    });
  }, [activeDashboard, actions]);

  const handleDone = useCallback(() => {
    if (saveStatus === 'error' && !unsavedWarningShown) {
      setUnsavedWarningShown(true);
      return;
    }
    actions.exitEditMode();
    setUnsavedWarningShown(false);
  }, [saveStatus, unsavedWarningShown, actions]);

  const handleResetConfirm = useCallback(() => {
    resetDashboard.mutate({} as Record<string, never>, {
      onSuccess: () => {
        setIsResetModalOpen(false);
        actions.exitEditMode();
      },
    });
  }, [resetDashboard, actions]);

  if (!activeDashboard) return null;

  const isEnforced = !activeDashboard.enforcement.allowUserCustomization;
  const sourceType = activeDashboard.source;

  return (
    <>
      <div className={clsx('flex items-center justify-between gap-4 mb-4', className)}>
        {/* Left: Dashboard name / switcher. The tier badge sits INSIDE the
            switcher trigger so the chevron stays last in the row — it opens the
            menu (which is also where a new dashboard is created), and reading
            "name › badge › chevron" makes that scope obvious. */}
        <div className="flex items-center gap-2 min-w-0">
          {isEnforced ? (
            <>
              <span className="text-lg font-semibold text-text truncate">
                {activeDashboard.name}
              </span>
              {sourceType !== 'user' && <TierBadge sourceType={sourceType} />}
            </>
          ) : (
            <DashboardSwitcher
              activeDashboard={activeDashboard}
              trailing={sourceType !== 'user' ? <TierBadge sourceType={sourceType} /> : undefined}
            />
          )}
        </div>

        {/* Right: Actions */}
        <div className="flex items-center gap-2">
          {!isEnforced &&
            (isEditMode ? (
              <>
                <SaveIndicator status={saveStatus} onRetry={retry} />
                <Button
                  variant="primary"
                  size="sm"
                  onPress={() => actions.toggleWidgetSelector()}
                  isDisabled={availableWidgets.length === 0}
                  className="px-3 h-8 text-[var(--color-text-on-primary)]"
                >
                  <Plus className="w-3.5 h-3.5 mr-1.5" />
                  {t('WIDGETS.ADD')}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => setIsResetModalOpen(true)}
                  className="px-3 h-8"
                >
                  <RefreshCw className="w-3.5 h-3.5 mr-1.5" />
                  {t('MANAGEMENT.RESET_TO_STANDARD')}
                </Button>
                <Button variant="secondary" size="sm" onPress={handleDone} className="px-3 h-8">
                  {t('MANAGEMENT.DONE')}
                </Button>
                {unsavedWarningShown && saveStatus === 'error' && (
                  <span className="text-xs text-danger">{t('MANAGEMENT.UNSAVED_WARNING')}</span>
                )}
              </>
            ) : (
              <Button variant="ghost" size="sm" onPress={handleCustomize} className="px-3 h-8">
                <Settings className="w-3.5 h-3.5 mr-1.5" />
                {t('MANAGEMENT.CUSTOMIZE')}
              </Button>
            ))}
          {/* Admin governance actions (save / remove tenant standard) are gated by
              the manage permission — NOT by user-customization enforcement. An
              admin who turns customization off must still be able to manage the
              standard, so AdminMenu renders regardless of `isEnforced`; it
              self-hides for non-admins. Hidden during a personal edit session to
              keep the edit toolbar focused. */}
          {!isEditMode && <AdminMenu activeDashboard={activeDashboard} />}
        </div>
      </div>

      {/* Update Banner (below control bar) */}
      {!isEnforced && <UpdateBanner activeDashboard={activeDashboard} />}

      {/* Widget Selector Modal */}
      <WidgetSelector
        isOpen={isWidgetSelectorOpen}
        onClose={() => actions.closeWidgetSelector()}
        availableWidgets={availableWidgets}
        onAddWidget={(type: WidgetType) => {
          addWidget(type);
        }}
      />

      {/* Reset Confirmation Modal. The Dialog primitive already applies its own
          `p-6`, so the sections carry NO extra horizontal padding — otherwise
          the body text and the action row sat double-inset and lined up with
          nothing. One padding box means the text's right edge, the buttons'
          right edge and the panel's inner edge all agree. */}
      <Dialog
        isOpen={isResetModalOpen}
        onClose={() => setIsResetModalOpen(false)}
        size="sm"
        aria-label={t('MANAGEMENT.RESET_TO_STANDARD')}
      >
        <div className="flex flex-col gap-4">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-xl bg-warning/15">
              <TriangleAlert className="w-6 h-6 text-warning" />
            </div>
            <span className="text-lg font-semibold">{t('MANAGEMENT.RESET_TO_STANDARD')}</span>
          </div>
          <p className="text-text-secondary text-sm leading-relaxed">
            {t('MANAGEMENT.RESET_CONFIRM')}
          </p>
          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsResetModalOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="danger"
              onPress={handleResetConfirm}
              isDisabled={resetDashboard.isPending}
              className="flex-1 whitespace-nowrap"
            >
              {/* Short label: "Reset to standard" wrapped to two lines in a
                  half-width button, making the action row taller than the
                  Cancel beside it. */}
              {t('MANAGEMENT.RESET')}
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}

function TierBadge({ sourceType }: { sourceType: string }) {
  const { t } = useI18n('dashboard');

  const label =
    sourceType === 'tenant-standard'
      ? t('MANAGEMENT.TIER_TENANT_STANDARD')
      : t('MANAGEMENT.TIER_PLATFORM_DEFAULT');

  return (
    <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-secondary/15 text-secondary border border-secondary/20">
      {label}
    </span>
  );
}
