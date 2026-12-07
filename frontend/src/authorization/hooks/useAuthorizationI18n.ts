/**
 * useAuthorizationI18n Hook
 *
 * Provides translated authorization messages using the i18n system.
 */

import { useCallback } from 'react';
import { useI18n } from '@/i18n';
import {
  ActionTranslationKeys,
  SubjectTranslationKeys,
  RoleTranslationKeys,
  PermissionErrorKeys,
} from '../constants';
import type { Action, Subject, Role } from '../constants';

/**
 * Return type for useAuthorizationI18n hook.
 */
export interface UseAuthorizationI18nReturn {
  /** Translate an action name */
  translateAction: (action: Action) => string;
  /** Translate a subject name */
  translateSubject: (subject: Subject) => string;
  /** Translate a role name */
  translateRole: (role: Role) => string;
  /** Translate an error key */
  translateError: (errorKey: keyof typeof PermissionErrorKeys) => string;
  /** Get a formatted access denied message */
  getAccessDeniedMessage: (action: Action, subject: Subject) => string;
}

/**
 * Hook for translated authorization messages.
 *
 * @returns Translation functions for authorization UI
 *
 * @example
 * const { translateAction, getAccessDeniedMessage } = useAuthorizationI18n();
 *
 * const message = getAccessDeniedMessage('update', 'Asset');
 * // "You don't have permission to update this Asset"
 */
export function useAuthorizationI18n(): UseAuthorizationI18nReturn {
  const { t } = useI18n('authorization');

  /**
   * Translate an action name.
   */
  const translateAction = useCallback(
    (action: Action): string => {
      const key = ActionTranslationKeys[action];
      return t(key);
    },
    [t]
  );

  /**
   * Translate a subject name.
   */
  const translateSubject = useCallback(
    (subject: Subject): string => {
      const key = SubjectTranslationKeys[subject];
      return t(key);
    },
    [t]
  );

  /**
   * Translate a role name.
   */
  const translateRole = useCallback(
    (role: Role): string => {
      const key = RoleTranslationKeys[role];
      return t(key);
    },
    [t]
  );

  /**
   * Translate an error key.
   */
  const translateError = useCallback(
    (errorKey: keyof typeof PermissionErrorKeys): string => {
      const key = PermissionErrorKeys[errorKey];
      return t(key);
    },
    [t]
  );

  /**
   * Get a formatted access denied message with action and subject interpolation.
   */
  const getAccessDeniedMessage = useCallback(
    (action: Action, subject: Subject): string => {
      const translatedAction = translateAction(action);
      const translatedSubject = translateSubject(subject);
      return t('ERRORS.ACCESS_DENIED_MESSAGE', {
        action: translatedAction,
        subject: translatedSubject,
      });
    },
    [t, translateAction, translateSubject]
  );

  return {
    translateAction,
    translateSubject,
    translateRole,
    translateError,
    getAccessDeniedMessage,
  };
}
