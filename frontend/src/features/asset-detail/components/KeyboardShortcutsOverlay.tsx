/**
 * KeyboardShortcutsOverlay Component
 *
 * Modal overlay showing available keyboard shortcuts grouped by category.
 *
 * @requirements 12.11
 */

import { useEffect, useRef } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { X, Keyboard } from 'lucide-react';
import { motion, AnimatePresence } from 'framer-motion';
import { KEYBOARD_SHORTCUTS, type KeyboardShortcut } from '../hooks/useAssetDetailKeyboard';

export interface KeyboardShortcutsOverlayProps {
  /** Whether the overlay is visible */
  isOpen: boolean;
  /** Callback to close the overlay */
  onClose: () => void;
  /** The shortcuts in effect on this page. Defaults to the page's own set. */
  shortcuts?: KeyboardShortcut[];
}

/**
 * Group shortcuts by category
 */
function groupShortcutsByCategory(shortcuts: KeyboardShortcut[]) {
  const groups: Record<string, KeyboardShortcut[]> = {
    navigation: [],
    playback: [],
    panels: [],
    general: [],
  };

  // Deduplicate shortcuts by key+modifiers combination
  const seen = new Set<string>();
  shortcuts.forEach((shortcut) => {
    const key = `${shortcut.key}-${shortcut.modifiers?.join(',') || ''}`;
    if (!seen.has(key)) {
      seen.add(key);
      groups[shortcut.category].push(shortcut);
    }
  });

  return groups;
}

/**
 * Format key for display
 */
function formatKey(key: string, modifiers?: string[]): string {
  const parts: string[] = [];

  if (modifiers?.includes('ctrl')) parts.push('Ctrl');
  if (modifiers?.includes('shift')) parts.push('Shift');
  if (modifiers?.includes('alt')) parts.push('Alt');
  if (modifiers?.includes('meta')) parts.push('⌘');

  // Format special keys
  const keyDisplay =
    {
      ' ': 'Space',
      ArrowLeft: '←',
      ArrowRight: '→',
      ArrowUp: '↑',
      ArrowDown: '↓',
      Escape: 'Esc',
      Home: 'Home',
      End: 'End',
    }[key] || key.toUpperCase();

  parts.push(keyDisplay);

  return parts.join(' + ');
}

/**
 * Category display names
 */
const CATEGORY_NAMES: Record<string, string> = {
  navigation: 'Navigation',
  playback: 'Playback',
  panels: 'Panels',
  general: 'General',
};

/**
 * KeyboardShortcutsOverlay component
 */
export function KeyboardShortcutsOverlay({
  isOpen,
  onClose,
  shortcuts = KEYBOARD_SHORTCUTS,
}: KeyboardShortcutsOverlayProps) {
  const overlayRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const groups = groupShortcutsByCategory(shortcuts);
  const { t } = useI18n(['assets', 'common']);

  // Focus trap and close on click outside
  useEffect(() => {
    if (!isOpen) return;

    const handleClickOutside = (event: MouseEvent) => {
      if (overlayRef.current && !overlayRef.current.contains(event.target as Node)) {
        onClose();
      }
    };

    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, [isOpen, onClose]);

  // Focus the close button when overlay opens
  useEffect(() => {
    if (isOpen && closeButtonRef.current) {
      closeButtonRef.current.focus();
    }
  }, [isOpen]);

  return (
    <AnimatePresence>
      {isOpen && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.2 }}
          className={clsx(
            'fixed inset-0 z-50 flex items-center justify-center',
            'bg-overlay-backdrop overlay-blur'
          )}
          role="dialog"
          aria-modal="true"
          aria-labelledby="shortcuts-title"
          aria-describedby="shortcuts-description"
        >
          <motion.div
            ref={overlayRef}
            initial={{ opacity: 0, scale: 0.95, y: 20 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: 20 }}
            transition={{ duration: 0.2 }}
            className={clsx(
              'relative max-w-2xl w-full mx-4 p-6 rounded-2xl',
              'bg-surface border border-border',
              'shadow-2xl'
            )}
          >
            {/* Header */}
            <div className="flex items-center justify-between mb-6">
              <div className="flex items-center gap-3">
                <Keyboard className="w-6 h-6 text-text-secondary" aria-hidden="true" />
                <h2 id="shortcuts-title" className="text-xl font-semibold text-text">
                  {t('KEYBOARD.TITLE')}
                </h2>
              </div>
              <button
                ref={closeButtonRef}
                type="button"
                onClick={onClose}
                className={clsx(
                  'p-2 rounded-lg transition-colors',
                  'text-text-secondary hover:text-text hover:bg-surface',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                )}
                aria-label={t('ACTIONS.CLOSE')}
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>

            {/* Description for screen readers */}
            <p id="shortcuts-description" className="sr-only">
              {t('KEYBOARD.DESCRIPTION')}
            </p>

            {/* Shortcuts grid */}
            <div
              className="grid grid-cols-1 md:grid-cols-2 gap-6"
              role="list"
              aria-label={t('KEYBOARD.TITLE')}
            >
              {Object.entries(groups).map(([category, shortcuts]) => {
                if (shortcuts.length === 0) return null;

                return (
                  <div key={category} role="listitem">
                    <h3
                      className="text-sm font-medium uppercase tracking-wider mb-3 text-text-secondary"
                      id={`shortcuts-category-${category}`}
                    >
                      {CATEGORY_NAMES[category]}
                    </h3>
                    <dl className="space-y-2" aria-labelledby={`shortcuts-category-${category}`}>
                      {shortcuts.map((shortcut, index) => (
                        <div
                          key={`${shortcut.key}-${index}`}
                          className="flex items-center justify-between py-1.5"
                        >
                          <dt className="text-sm text-text">{shortcut.description}</dt>
                          <dd>
                            <kbd
                              className={clsx(
                                'px-2 py-1 text-xs font-mono rounded',
                                'bg-surface text-text-secondary',
                                'border border-border'
                              )}
                            >
                              {formatKey(shortcut.key, shortcut.modifiers)}
                            </kbd>
                          </dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                );
              })}
            </div>

            {/* Footer hint */}
            <div className="mt-6 pt-4 border-t border-border">
              <p className="text-xs text-center text-text-secondary/70">
                {t('KEYBOARD.TOGGLE_HINT')}
              </p>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
