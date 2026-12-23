import { useState, useCallback } from 'react';
import { motion } from 'framer-motion';
import clsx from 'clsx';
import { Shield, Lock } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Chip, Input, Label, TextField, Skeleton, Spinner } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import type { MeAccount } from '../types/me.types';

interface SecurityCardProps {
  account: MeAccount | undefined;
  isLoading: boolean;
  /** Resolves true when the password changed; the form stays open otherwise. */
  onChangePassword: (data: { currentPassword: string; newPassword: string }) => Promise<boolean>;
  isChangingPassword: boolean;
}

export function SecurityCard({
  account,
  isLoading,
  onChangePassword,
  isChangingPassword,
}: SecurityCardProps) {
  const { t } = useI18n('settings');
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showForm, setShowForm] = useState(false);

  const passwordsMatch = newPassword === confirmPassword;
  const canSubmit = currentPassword.length > 0 && newPassword.length >= 14 && passwordsMatch;

  const handleSubmit = useCallback(async () => {
    if (!canSubmit || isChangingPassword) return;
    logger.info('[SecurityCard] Password change submitted');
    const changed = await onChangePassword({ currentPassword, newPassword });
    // Clear the current password either way; keep the form open on failure so
    // the user can correct it (the error is shown as a toast).
    setCurrentPassword('');
    if (!changed) return;
    setNewPassword('');
    setConfirmPassword('');
    setShowForm(false);
  }, [canSubmit, isChangingPassword, currentPassword, newPassword, onChangePassword]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Enter' && canSubmit) void handleSubmit();
    },
    [canSubmit, handleSubmit]
  );

  if (isLoading) {
    return (
      <div
        className={clsx(surfaceClasses('card'), 'p-6')}
        role="region"
        aria-label={t('PROFILE.SECURITY_SECTION')}
      >
        <Skeleton className="w-40 h-6 rounded-lg mb-4" />
        <Skeleton className="w-full h-10 rounded-lg mb-3" />
        <Skeleton className="w-32 h-8 rounded-lg" />
      </div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3, delay: 0.1 }}
      className={clsx(surfaceClasses('card'), 'p-6')}
      role="region"
      aria-label={t('PROFILE.SECURITY_SECTION')}
    >
      <div className="flex items-center gap-2 mb-4">
        <Shield className="w-5 h-5 text-primary" />
        <h2 className="text-lg font-semibold text-text">{t('PROFILE.ACCOUNT_SECURITY')}</h2>
      </div>

      {/* MFA Status */}
      <div className="flex items-center gap-3 mb-6">
        {account?.mfaEnabled ? (
          <>
            <Chip color="success" size="sm">
              {t('PROFILE.MFA_ENABLED')}
            </Chip>
            <span className="text-sm text-text-secondary">{t('PROFILE.MFA_PROTECTED')}</span>
          </>
        ) : (
          <>
            <Chip color="warning" size="sm">
              {t('PROFILE.PASSWORD_PROTECTED_CHIP')}
            </Chip>
            <span className="text-sm text-text-secondary">{t('PROFILE.PASSWORD_PROTECTED')}</span>
          </>
        )}
      </div>

      {/* Change Password */}
      {!showForm ? (
        <Button variant="default" onPress={() => setShowForm(true)}>
          <Lock className="w-4 h-4" />
          {t('PROFILE.CHANGE_PASSWORD')}
        </Button>
      ) : (
        <div className="space-y-3" role="form" aria-label={t('PROFILE.CHANGE_PASSWORD')}>
          <TextField
            type="password"
            value={currentPassword}
            onChange={setCurrentPassword}
            aria-label={t('PROFILE.CURRENT_PASSWORD')}
          >
            <Label>{t('PROFILE.CURRENT_PASSWORD')}</Label>
            <Input onKeyDown={handleKeyDown} />
          </TextField>

          <TextField
            type="password"
            value={newPassword}
            onChange={setNewPassword}
            aria-label={t('PROFILE.NEW_PASSWORD')}
          >
            <Label>{t('PROFILE.NEW_PASSWORD')}</Label>
            <Input onKeyDown={handleKeyDown} />
            <span className="text-xs text-text-secondary mt-1">
              {t('VALIDATION.MIN_LENGTH', { count: 14 })}
            </span>
          </TextField>

          <TextField
            type="password"
            value={confirmPassword}
            onChange={setConfirmPassword}
            isInvalid={confirmPassword.length > 0 && !passwordsMatch}
            aria-label={t('PROFILE.CONFIRM_NEW_PASSWORD')}
          >
            <Label>{t('PROFILE.CONFIRM_NEW_PASSWORD')}</Label>
            <Input onKeyDown={handleKeyDown} />
            {confirmPassword.length > 0 && !passwordsMatch && (
              <span className="text-xs text-danger mt-1">{t('VALIDATION.PASSWORD_MISMATCH')}</span>
            )}
          </TextField>

          <div className="flex gap-2 pt-2">
            <Button
              variant="default"
              onPress={() => void handleSubmit()}
              isDisabled={!canSubmit || isChangingPassword}
            >
              {isChangingPassword ? <Spinner size="sm" /> : t('PROFILE.CHANGE_PASSWORD')}
            </Button>
            <Button
              variant="ghost"
              onPress={() => {
                setShowForm(false);
                setCurrentPassword('');
                setNewPassword('');
                setConfirmPassword('');
              }}
            >
              {t('ACTIONS.CANCEL')}
            </Button>
          </div>
        </div>
      )}
    </motion.div>
  );
}
