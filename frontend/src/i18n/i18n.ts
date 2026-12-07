import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import LanguageDetector from 'i18next-browser-languagedetector';
import { normalizeLanguage } from './normalizeLanguage';
import { logger } from '@/utils/logger';

// English locale imports
import enCommon from './locales/en/common.json';
import enMedia from './locales/en/media.json';
import enNavigation from './locales/en/navigation.json';
import enSettings from './locales/en/settings.json';
import enAssets from './locales/en/assets.json';
import enCollections from './locales/en/collections.json';
import enEntities from './locales/en/entities.json';
import enWorkflows from './locales/en/workflows.json';
import enSearch from './locales/en/search.json';
import enDashboard from './locales/en/dashboard.json';
import enChat from './locales/en/chat.json';
import enAgents from './locales/en/agents.json';
import enNotifications from './locales/en/notifications.json';
import enUploads from './locales/en/uploads.json';
import enAuth from './locales/en/auth.json';
import enAuthorization from './locales/en/authorization.json';
import enPermissions from './locales/en/permissions.json';
import enIntegrations from './locales/en/integrations.json';
import enReview from './locales/en/review.json';
import enPrompts from './locales/en/prompts.json';
import enTemplates from './locales/en/templates.json';
import enHelp from './locales/en/help.json';
import enOnboarding from './locales/en/onboarding.json';

// French locale imports
import frCommon from './locales/fr/common.json';
import frMedia from './locales/fr/media.json';
import frNavigation from './locales/fr/navigation.json';
import frSettings from './locales/fr/settings.json';
import frAssets from './locales/fr/assets.json';
import frCollections from './locales/fr/collections.json';
import frEntities from './locales/fr/entities.json';
import frWorkflows from './locales/fr/workflows.json';
import frSearch from './locales/fr/search.json';
import frDashboard from './locales/fr/dashboard.json';
import frChat from './locales/fr/chat.json';
import frAgents from './locales/fr/agents.json';
import frNotifications from './locales/fr/notifications.json';
import frUploads from './locales/fr/uploads.json';
import frAuth from './locales/fr/auth.json';
import frAuthorization from './locales/fr/authorization.json';
import frPermissions from './locales/fr/permissions.json';
import frIntegrations from './locales/fr/integrations.json';
import frReview from './locales/fr/review.json';
import frPrompts from './locales/fr/prompts.json';
import frTemplates from './locales/fr/templates.json';
import frHelp from './locales/fr/help.json';
import frOnboarding from './locales/fr/onboarding.json';
import enDataGrid from './locales/en/data-grid.json';
import enSchema from './locales/en/schema.json';
import frDataGrid from './locales/fr/data-grid.json';
import frSchema from './locales/fr/schema.json';

export const defaultNS = 'common';

export const resources = {
  en: {
    common: enCommon,
    media: enMedia,
    navigation: enNavigation,
    settings: enSettings,
    assets: enAssets,
    collections: enCollections,
    entities: enEntities,
    workflows: enWorkflows,
    search: enSearch,
    dashboard: enDashboard,
    chat: enChat,
    agents: enAgents,
    notifications: enNotifications,
    uploads: enUploads,
    auth: enAuth,
    authorization: enAuthorization,
    permissions: enPermissions,
    integrations: enIntegrations,
    review: enReview,
    prompts: enPrompts,
    templates: enTemplates,
    help: enHelp,
    onboarding: enOnboarding,
    'data-grid': enDataGrid,
    schema: enSchema,
  },
  fr: {
    common: frCommon,
    media: frMedia,
    navigation: frNavigation,
    settings: frSettings,
    assets: frAssets,
    collections: frCollections,
    entities: frEntities,
    workflows: frWorkflows,
    search: frSearch,
    dashboard: frDashboard,
    chat: frChat,
    agents: frAgents,
    notifications: frNotifications,
    uploads: frUploads,
    auth: frAuth,
    authorization: frAuthorization,
    permissions: frPermissions,
    integrations: frIntegrations,
    review: frReview,
    prompts: frPrompts,
    templates: frTemplates,
    help: frHelp,
    onboarding: frOnboarding,
    'data-grid': frDataGrid,
    schema: frSchema,
  },
} as const;

/**
 * Namespace type for type-safe translations
 */
export type I18nNamespace = keyof (typeof resources)['en'];

/**
 * All supported language codes
 */
export type SupportedLanguageCode = keyof typeof resources;

/**
 * Missing key handler for development debugging.
 * Logs missing translation keys to console in development mode.
 */
const missingKeyHandler = (
  lngs: readonly string[],
  ns: string,
  key: string,
  fallbackValue: string
): void => {
  if (import.meta.env.DEV) {
    logger.warn('[i18n] Missing translation key', {
      key: `${ns}:${key}`,
      languages: lngs.join(', '),
      fallback: fallbackValue,
      hint: `Add this key to: src/i18n/locales/{lang}/${ns}.json`,
    });
  }
};

/**
 * Keep `<html lang dir>` on the language actually rendered.
 *
 * Registered before `init` so it also runs for the language the detector
 * restores on page load (from localStorage or the browser), not only for a
 * switch made in the app. Without it a reload rendered French under
 * `lang="en"`, and screen readers read it with English pronunciation.
 */
export function syncDocumentLanguage(lng: string | undefined): void {
  if (!lng || typeof document === 'undefined') return;
  document.documentElement.lang = lng;
  document.documentElement.dir = i18n.dir(lng);
}

i18n.on('languageChanged', syncDocumentLanguage);

i18n
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    resources,
    defaultNS,
    fallbackLng: 'en',

    ns: [
      'common',
      'media',
      'navigation',
      'settings',
      'assets',
      'collections',
      'entities',
      'workflows',
      'search',
      'dashboard',
      'chat',
      'agents',
      'notifications',
      'uploads',
      'auth',
      'authorization',
      'permissions',
      'integrations',
      'review',
      'prompts',
      'templates',
      'help',
      'onboarding',
      'schema',
    ],

    // Use dot as key separator for nested JSON structure (e.g., "ACTIONS.SAVE" → { ACTIONS: { SAVE: "Save" } })
    keySeparator: '.',

    // Fall back to common namespace for shared keys (e.g., ACTIONS, LABELS, ERRORS)
    fallbackNS: 'common',

    interpolation: {
      escapeValue: false,
    },

    detection: {
      // Priority: localStorage → browser language → system language
      order: ['localStorage', 'navigator', 'htmlTag'],
      caches: ['localStorage'],
      lookupLocalStorage: 'i18nextLng',
      // A POSIX locale (`en-US@posix`) is not a BCP-47 tag and makes every Intl
      // constructor throw; normalise at detection so no consumer ever sees one.
      // Applies to the localStorage cache too, so a bad value self-heals.
      convertDetectedLanguage: normalizeLanguage,
    },

    react: {
      useSuspense: false,
      // Re-render translated components when the language or the user's time
      // zone changes (shared/utils/timeZone.ts emits timeZoneChanged), so every
      // formatted date follows either.
      bindI18n: 'languageChanged timeZoneChanged',
    },

    // Development debugging: log missing keys
    saveMissing: import.meta.env.DEV,
    missingKeyHandler,

    // Return key path as fallback for easier debugging
    returnEmptyString: false,
  });

export default i18n;
