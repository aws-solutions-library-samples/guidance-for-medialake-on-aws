import { useState } from 'react';
import { Button, Dropdown } from '@/config/design-system';
import { Languages as LanguageIcon, Check as CheckIcon } from 'lucide-react';
import { motion, AnimatePresence } from 'framer-motion';
import { clsx } from 'clsx';
import { useI18n } from '@/hooks/useI18n';
import { useChangeLanguage } from '@/features/me/hooks/useLanguagePreference';
import { supportedLanguages, type SupportedLanguage } from '@/i18n';
import { logger } from '@/utils/logger';

interface LanguageSwitcherProps {
  className?: string;
  variant?: 'button' | 'dropdown';
  showLabel?: boolean;
}

export function LanguageSwitcher({
  className,
  variant = 'dropdown',
  showLabel = false,
}: LanguageSwitcherProps) {
  const { t, currentLanguage } = useI18n('common');
  // Saves the choice as the user's preference when signed in; local-only otherwise.
  const changeLanguage = useChangeLanguage();
  const [isChanging, setIsChanging] = useState(false);

  const handleLanguageChange = async (langCode: string) => {
    setIsChanging(true);
    try {
      await changeLanguage(langCode as SupportedLanguage);
    } catch (error) {
      logger.error('[LanguageSwitcher] Failed to change language', {
        error: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setTimeout(() => setIsChanging(false), 300);
    }
  };

  const currentLang = supportedLanguages.find((lang) => lang.code === currentLanguage);

  if (variant === 'button') {
    return (
      <div className={clsx('flex gap-2', className)}>
        {supportedLanguages.map((lang) => (
          <Button
            key={lang.code}
            size="sm"
            variant={currentLanguage === lang.code ? 'primary' : 'ghost'}
            onPress={() => handleLanguageChange(lang.code)}
            isDisabled={isChanging}
            className={clsx(
              'min-w-16 transition-all duration-200',
              currentLanguage === lang.code
                ? 'surface-backdrop bg-primary/80 border border-primary/30'
                : ''
            )}
            aria-label={t('ACCESSIBILITY.SWITCH_TO_LANGUAGE', { language: lang.name })}
            aria-current={currentLanguage === lang.code ? 'true' : 'false'}
          >
            <motion.span
              initial={false}
              animate={{ scale: currentLanguage === lang.code ? 1.1 : 1 }}
              transition={{ duration: 0.2 }}
            >
              {lang.code.toUpperCase()}
            </motion.span>
          </Button>
        ))}
      </div>
    );
  }

  return (
    <Dropdown>
      <Button
        variant="ghost"
        size="sm"
        isDisabled={isChanging}
        className={clsx(className)}
        aria-label={t('ACCESSIBILITY.LANGUAGE')}
        aria-haspopup="menu"
        aria-expanded="false"
      >
        <LanguageIcon className="w-4 h-4" aria-hidden="true" />
        <AnimatePresence mode="wait">
          <motion.span
            key={currentLanguage}
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 10 }}
            transition={{ duration: 0.2 }}
            className="font-medium"
          >
            {showLabel ? currentLang?.nativeName : currentLang?.code.toUpperCase()}
          </motion.span>
        </AnimatePresence>
      </Button>

      <Dropdown.Popover>
        <Dropdown.Menu
          aria-label={t('ACCESSIBILITY.LANGUAGE_SELECTION')}
          selectedKeys={[currentLanguage]}
          selectionMode="single"
          onAction={(key: string | number) => handleLanguageChange(key as string)}
        >
          {supportedLanguages.map((lang) => (
            <Dropdown.Item
              id={lang.code}
              key={lang.code}
              textValue={lang.name}
              className={clsx(
                'transition-all duration-200',
                currentLanguage === lang.code
                  ? 'bg-primary/20 text-primary'
                  : 'hover:bg-overlay-light'
              )}
            >
              {currentLanguage === lang.code ? (
                <motion.div
                  initial={{ scale: 0, opacity: 0 }}
                  animate={{ scale: 1, opacity: 1 }}
                  transition={{ duration: 0.2, ease: 'easeOut' }}
                  className="mr-2"
                >
                  <CheckIcon className="w-4 h-4 text-primary" aria-hidden="true" />
                </motion.div>
              ) : (
                <div className="w-4 h-4 mr-2" aria-hidden="true" />
              )}
              <div className="flex flex-col">
                <span className="font-medium">{lang.nativeName}</span>
                <span className="text-xs text-muted-foreground">{lang.name}</span>
              </div>
            </Dropdown.Item>
          ))}
        </Dropdown.Menu>
      </Dropdown.Popover>
    </Dropdown>
  );
}
