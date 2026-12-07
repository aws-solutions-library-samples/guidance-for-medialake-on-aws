/**
 * AuthLoadingScreen Component
 *
 * Full-screen loading indicator displayed while authentication status
 * is being determined. Uses GPU-accelerated animations for smooth performance.
 */

import { motion } from 'framer-motion';
import { Spinner } from '@/config/design-system';
import { useI18n } from '@/i18n';

interface AuthLoadingScreenProps {
  /** Optional message to display below the spinner */
  message?: string;
}

/**
 * Full-screen loading screen with app branding
 * Displayed while auth status is being determined
 */
export function AuthLoadingScreen({ message }: AuthLoadingScreenProps) {
  const { t } = useI18n(['common']);
  const displayMessage = message ?? t('APP.LOADING');
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      {/* Background - supports both dark and light themes */}
      <div className="absolute inset-0 bg-gradient-to-br from-background via-surface to-background" />

      {/* Subtle animated gradient overlay - GPU accelerated */}
      <motion.div
        className="absolute inset-0 opacity-30"
        initial={{ opacity: 0 }}
        animate={{ opacity: 0.3 }}
        transition={{ duration: 0.5 }}
      >
        <div className="absolute inset-0 bg-gradient-to-tr from-primary/10 via-transparent to-secondary/10" />
      </motion.div>

      {/* Content container with entrance animation */}
      <motion.div
        className="relative z-10 flex flex-col items-center gap-6"
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.4, ease: 'easeOut' }}
      >
        {/* App Logo/Branding */}
        <motion.div
          className="flex items-center gap-3"
          initial={{ scale: 0.9 }}
          animate={{ scale: 1 }}
          transition={{ duration: 0.3, delay: 0.1 }}
        >
          {/* Logo icon */}
          <div className="w-12 h-12 rounded-xl bg-surface surface-backdrop flex items-center justify-center border-border border">
            <svg
              className="w-7 h-7 text-primary"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              strokeWidth={1.5}
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                d="M2.25 15.75l5.159-5.159a2.25 2.25 0 013.182 0l5.159 5.159m-1.5-1.5l1.409-1.409a2.25 2.25 0 013.182 0l2.909 2.909m-18 3.75h16.5a1.5 1.5 0 001.5-1.5V6a1.5 1.5 0 00-1.5-1.5H3.75A1.5 1.5 0 002.25 6v12a1.5 1.5 0 001.5 1.5zm10.5-11.25h.008v.008h-.008V8.25zm.375 0a.375.375 0 11-.75 0 .375.375 0 01.75 0z"
              />
            </svg>
          </div>
          <span className="text-2xl font-semibold text-text">{t('APP.TITLE')}</span>
        </motion.div>

        {/* Spinner - v3 uses size/color only (no classNames) */}
        <Spinner size="lg" color="current" />

        {/* Loading message */}
        <motion.p
          className="text-sm text-text-secondary"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ duration: 0.3, delay: 0.2 }}
        >
          {displayMessage}
        </motion.p>
      </motion.div>
    </div>
  );
}
