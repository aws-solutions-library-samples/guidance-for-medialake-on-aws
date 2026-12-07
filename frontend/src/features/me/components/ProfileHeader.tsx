import { useState, useCallback } from 'react';
import { motion } from 'framer-motion';
import clsx from 'clsx';
import { Check, Pencil, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Avatar, Button, Chip, Input, TextField, Skeleton, Spinner } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { getInitials } from '@/shared/utils';
import type { MeProfile } from '../types/me.types';

interface ProfileHeaderProps {
  profile: MeProfile | undefined;
  isLoading: boolean;
  onUpdateDisplayName: (name: string) => void;
  isUpdating: boolean;
}

function formatMemberSince(dateStr: string | null | undefined, language: string): string {
  if (!dateStr) return '';
  try {
    return new Intl.DateTimeFormat(language, {
      year: 'numeric',
      month: 'long',
      day: 'numeric',
    }).format(new Date(dateStr));
  } catch {
    return dateStr;
  }
}

export function ProfileHeader({
  profile,
  isLoading,
  onUpdateDisplayName,
  isUpdating,
}: ProfileHeaderProps) {
  const { t, currentLanguage } = useI18n('settings');
  const [isEditing, setIsEditing] = useState(false);
  const [editValue, setEditValue] = useState('');

  const handleStartEdit = useCallback(() => {
    if (profile) {
      setEditValue(profile.displayName);
      setIsEditing(true);
    }
  }, [profile]);

  const handleSave = useCallback(() => {
    if (editValue.trim()) {
      onUpdateDisplayName(editValue.trim());
      setIsEditing(false);
    }
  }, [editValue, onUpdateDisplayName]);

  const handleCancel = useCallback(() => {
    setIsEditing(false);
    setEditValue('');
  }, []);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Enter') handleSave();
      if (e.key === 'Escape') handleCancel();
    },
    [handleSave, handleCancel]
  );

  if (isLoading) {
    return (
      <div
        className={clsx(surfaceClasses('card'), 'p-8')}
        role="region"
        aria-label={t('PROFILE.PROFILE_HEADER')}
      >
        <div className="flex items-center gap-6">
          <Skeleton className="w-20 h-20 rounded-full" />
          <div className="flex-1 space-y-3">
            <Skeleton className="w-48 h-7 rounded-lg" />
            <Skeleton className="w-64 h-5 rounded-lg" />
            <Skeleton className="w-36 h-4 rounded-lg" />
          </div>
        </div>
      </div>
    );
  }

  if (!profile) return null;

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className={clsx(surfaceClasses('card'), 'p-8')}
      role="region"
      aria-label={t('PROFILE.PROFILE_HEADER')}
    >
      <div className="flex items-center gap-6 flex-wrap">
        <Avatar className="w-20 h-20 text-2xl bg-primary/20 text-primary" aria-hidden="true">
          {profile.avatarUrl ? (
            <Avatar.Image src={profile.avatarUrl} alt={profile.displayName} />
          ) : null}
          <Avatar.Fallback>{getInitials(profile.displayName, profile.email)}</Avatar.Fallback>
        </Avatar>

        <div className="flex-1 min-w-0">
          {/* Display Name */}
          <div className="flex items-center gap-3 mb-2">
            {isEditing ? (
              <div
                className="flex items-center gap-2"
                role="group"
                aria-label={t('PROFILE.EDITING_DISPLAY_NAME')}
              >
                <TextField
                  value={editValue}
                  onChange={setEditValue}
                  aria-label={t('PROFILE.DISPLAY_NAME')}
                >
                  <Input onKeyDown={handleKeyDown} autoFocus />
                </TextField>
                <Button
                  isIconOnly
                  size="sm"
                  variant="default"
                  onPress={handleSave}
                  isDisabled={isUpdating}
                  aria-label={t('PROFILE.SAVE_DISPLAY_NAME')}
                >
                  {isUpdating ? <Spinner size="sm" /> : <Check className="w-4 h-4" />}
                </Button>
                <Button
                  isIconOnly
                  size="sm"
                  variant="ghost"
                  onPress={handleCancel}
                  aria-label={t('PROFILE.CANCEL_EDITING')}
                >
                  <X className="w-4 h-4" />
                </Button>
              </div>
            ) : (
              <>
                <h2 className="text-2xl font-semibold text-text truncate">{profile.displayName}</h2>
                <Button
                  isIconOnly
                  size="sm"
                  variant="ghost"
                  onPress={handleStartEdit}
                  aria-label={t('PROFILE.EDIT_DISPLAY_NAME')}
                >
                  <Pencil className="w-4 h-4 text-text-secondary" />
                </Button>
              </>
            )}
          </div>

          {/* Email + Verified */}
          <div className="flex items-center gap-2 mb-1">
            <span className="text-text-secondary">{profile.email}</span>
            <Chip size="sm" color="success">
              {t('PROFILE.VERIFIED')}
            </Chip>
          </div>

          {/* Member Since + Tenant */}
          <div className="flex items-center gap-4 text-sm text-text-secondary flex-wrap">
            {profile.memberSince && (
              <span>
                {t('PROFILE.MEMBER_SINCE')}{' '}
                {formatMemberSince(profile.memberSince, currentLanguage)}
              </span>
            )}
            {profile.tenant && (
              <span>
                {t('PROFILE.TENANT')}: <span className="text-text">{profile.tenant.name}</span>
              </span>
            )}
          </div>
        </div>
      </div>
    </motion.div>
  );
}
