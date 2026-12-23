/**
 * Login Route
 *
 * Public route for user authentication. Redirects to home if already authenticated.
 * Updated to follow React Aria best practices for accessibility and form handling.
 */

import { createFileRoute, redirect, useNavigate } from '@tanstack/react-router';
import { useState, useEffect, useRef } from 'react';
import { motion } from 'framer-motion';
import {
  Form,
  Input,
  Button,
  Card,
  Separator,
  Spinner,
  TextField,
  Label,
} from '@/config/design-system';
import { Lock, User, ArrowRight } from 'lucide-react';
import { BrandMark } from '@/shared/components/ui/BrandMark';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { useAuth, getRedirectUrl, saveOAuthRedirect, AuthLoadingScreen } from '@/features/auth';
import { getAuthSession } from '@/features/auth/store/authStore';
import { takePasswordFromFragment } from '@/features/auth/utils/prefilledPassword';
import { getAwsConfig } from '@/config/awsConfig';
import { ThemeBackground } from '@/shared/components/effects/ThemeBackground';

/**
 * Search params for login route
 */
interface LoginSearchParams {
  redirect?: string;
  message?: string;
  /** Deep-link the form into a specific mode, e.g. the password-reset email links
   * here with `mode=reset` so the user lands on the code + new-password screen
   * instead of the credentials sign-in. */
  mode?: 'reset';
  /** Email to prefill (e.g. from the reset-password email link). */
  email?: string;
}

export const Route = createFileRoute('/login')({
  validateSearch: (search: Record<string, unknown>): LoginSearchParams => ({
    redirect: typeof search.redirect === 'string' ? search.redirect : undefined,
    message: typeof search.message === 'string' ? search.message : undefined,
    mode: search.mode === 'reset' ? 'reset' : undefined,
    email: typeof search.email === 'string' ? search.email : undefined,
  }),
  beforeLoad: ({ search }) => {
    const session = getAuthSession();

    // If already authenticated, honor the (validated) redirect target instead
    // of unconditionally sending the user home — this keeps deep links intact.
    if (session.status === 'AUTHENTICATED') {
      throw redirect({ to: getRedirectUrl({ redirect: search.redirect }) as '/' });
    }
  },
  component: LoginPage,
});

/**
 * Login form mode
 */
type LoginMode = 'credentials' | 'mfa' | 'new-password' | 'forgot-password' | 'reset-code';

let prefilledPasswordRead: string | undefined;

/** Read the fragment password once; repeat calls return that first answer until released. */
function takePrefilledPassword(): string {
  prefilledPasswordRead ??= takePasswordFromFragment();
  return prefilledPasswordRead;
}

function releasePrefilledPassword(): void {
  prefilledPasswordRead = undefined;
}

/**
 * LoginPage Component
 *
 * Handles user authentication with support for:
 * - Email/password credentials
 * - MFA code verification
 * - New password requirement
 * - Password reset flow
 */
function LoginPage() {
  const navigate = useNavigate();
  const searchParams = Route.useSearch();
  const redirectParam = searchParams.redirect;
  const message = searchParams.message;
  const initialMode = searchParams.mode;
  const initialEmail = searchParams.email;
  const {
    session,
    signIn,
    signInWithOAuth,
    respondToChallenge,
    initiatePasswordReset,
    resetPassword,
    clearError,
  } = useAuth();
  // Enterprise federation: render an SSO button per configured IdP.
  const federatedIdps = getAwsConfig()?.federatedIdps ?? [];
  const { t } = useI18n('common');

  // Form state — the password-reset email deep-links with `?mode=reset&email=…`
  // so the user lands directly on the code + new-password screen.
  const [formMode, setFormMode] = useState<LoginMode>(
    initialMode === 'reset' ? 'reset-code' : 'credentials'
  );
  const [email, setEmail] = useState(initialEmail ?? '');
  const [prefilledPassword] = useState(takePrefilledPassword);
  const [password, setPassword] = useState(prefilledPassword);
  const [mfaCode, setMfaCode] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [resetCode, setResetCode] = useState('');
  // True from the first render when a prefilled link signs in on arrival (see below).
  const [isSubmitting, setIsSubmitting] = useState(() => !!(prefilledPassword && initialEmail));
  const [localError, setLocalError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(message || null);

  // Post-auth navigation must fire exactly once. While the redirect navigation
  // is in flight, this component re-renders against the pending location whose
  // search no longer has `redirect`; without the guard the effect re-runs with
  // redirectParam=undefined and stomps the deep link with the '/' fallback.
  const hasNavigatedRef = useRef(false);

  // Watch for auth status changes
  const [seenStatus, setSeenStatus] = useState<typeof session.status | null>(null);
  if (seenStatus !== session.status) {
    setSeenStatus(session.status);
    if (session.status === 'MFA_REQUIRED') setFormMode('mfa');
    else if (session.status === 'NEW_PASSWORD_REQUIRED') setFormMode('new-password');
  }
  useEffect(() => {
    if (session.status === 'AUTHENTICATED' && !hasNavigatedRef.current) {
      // Redirect after successful auth
      hasNavigatedRef.current = true;
      const redirectTo = getRedirectUrl({ redirect: redirectParam });
      navigate({ to: redirectTo });
    }
  }, [session.status, navigate, redirectParam]);

  // Get error message to display
  const errorMessage = localError || session.error?.userFacingMessage || null;

  /**
   * Sign in with the given credentials. Shared by the form and the prefilled link.
   */
  const submitCredentials = async (signInEmail: string, signInPassword: string) => {
    setLocalError(null);
    clearError();
    setIsSubmitting(true);

    try {
      await signIn(signInEmail, signInPassword);
    } catch {
      // Error is handled by auth context and displayed via session.error
    } finally {
      setIsSubmitting(false);
    }
  };

  /**
   * Handle credentials form submission
   */
  const handleCredentialsSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    await submitCredentials(email, password);
  };

  // A prefilled-credentials link (the ops console's one-click "Log me in") carries
  // the password in the URL FRAGMENT: `/login?email=…#password=…`. A fragment is
  // never sent to CloudFront, so it stays out of access logs and Referer headers.
  // Read it once and strip it straight away, so it does not linger in the address
  // bar or the history entry — then, with the email from `?email=`, sign straight
  // in. A failed attempt leaves both fields filled and the error shown, so the
  // person can still press Sign in themselves.
  //
  // The password is read in a useState initializer (state set from an effect would cost a
  // second render). StrictMode runs initializers twice and the second run would find the
  // fragment already stripped, so `takePrefilledPassword` holds the first answer until the
  // mount effect below releases it. That effect's StrictMode re-run is guarded by a ref, so
  // it signs in only once.
  const prefillTakenRef = useRef(false);
  useEffect(() => {
    if (prefillTakenRef.current) return;
    prefillTakenRef.current = true;
    releasePrefilledPassword();
    if (prefilledPassword && initialEmail) {
      // The same sign-in as `submitCredentials`; `isSubmitting` already starts true for it.
      clearError();
      void (async () => {
        try {
          await signIn(initialEmail, prefilledPassword);
        } catch {
          // Error is handled by auth context and displayed via session.error
        } finally {
          setIsSubmitting(false);
        }
      })();
    }
    // Mount-only: the fragment exists once, at arrival.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /**
   * Handle MFA code submission
   */
  const handleMfaSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    clearError();
    setIsSubmitting(true);

    try {
      await respondToChallenge('MFA', { code: mfaCode });
    } catch {
      // Error handled by auth context
    } finally {
      setIsSubmitting(false);
    }
  };

  /**
   * Handle new password submission
   */
  const handleNewPasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    clearError();

    if (newPassword !== confirmPassword) {
      setLocalError(t('VALIDATION.PASSWORD_MISMATCH'));
      return;
    }

    setIsSubmitting(true);

    try {
      await respondToChallenge('NEW_PASSWORD', { newPassword });
    } catch {
      // Error handled by auth context
    } finally {
      setIsSubmitting(false);
    }
  };

  /**
   * Handle forgot password initiation
   */
  const handleForgotPasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    clearError();
    setIsSubmitting(true);

    try {
      await initiatePasswordReset(email);
      setSuccessMessage(t('AUTH.RESET_CODE_SENT'));
      setFormMode('reset-code');
    } catch {
      // Error handled by auth context
    } finally {
      setIsSubmitting(false);
    }
  };

  /**
   * Handle password reset completion
   */
  const handleResetCodeSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    clearError();

    if (newPassword !== confirmPassword) {
      setLocalError(t('VALIDATION.PASSWORD_MISMATCH'));
      return;
    }

    setIsSubmitting(true);

    try {
      await resetPassword(email, resetCode, newPassword);
      setSuccessMessage(t('AUTH.RESET_SUCCESS'));
      setFormMode('credentials');
      setPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setResetCode('');
    } catch {
      // Error handled by auth context
    } finally {
      setIsSubmitting(false);
    }
  };

  // Show loading screen while checking auth status
  if (session.status === 'LOADING') {
    return <AuthLoadingScreen message={t('APP.LOADING')} />;
  }

  // Common input class names for icon styling
  const iconClassName = clsx('w-4 h-4 transition-colors duration-300', 'text-text-secondary');

  return (
    <div className="min-h-screen flex items-center justify-center p-4 relative overflow-hidden">
      {/* Themed background — the auth shell renders the active theme's
          authored backdrop (slate's quiet atmosphere, aurora's mesh, flat
          for solid-first themes) instead of a hardcoded canvas. */}
      <ThemeBackground />

      {/* Decorative Gradient Blobs */}
      <div
        className="absolute top-0 left-0 w-96 h-96 rounded-full blur-3xl opacity-20 transition-colors duration-1000 bg-primary"
        style={{ transform: 'translate(-50%, -50%)' }}
      />
      <div
        className="absolute bottom-0 right-0 w-96 h-96 rounded-full blur-3xl opacity-20 transition-colors duration-1000 bg-secondary"
        style={{ transform: 'translate(50%, 50%)' }}
      />

      {/* Login Card */}
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.4 }}
        className="relative z-10 w-full max-w-md"
      >
        <Card
          className={clsx('surface-elevated-backdrop surface-noise transition-all duration-1000')}
        >
          <Card.Header className="flex flex-col gap-3 pt-8 pb-0">
            {/* Logo — the same mark as the browser favicon */}
            <div className="flex flex-col items-center justify-center gap-2">
              <BrandMark className="h-14 w-14 text-primary drop-shadow-[0_0_18px_var(--color-primary-glow)] transition-colors duration-1000" />
              <h1 className="text-2xl font-bold transition-colors duration-1000 text-text">
                {t('APP.TITLE')}
              </h1>
            </div>

            {/* Subtitle */}
            <p className="text-sm text-center transition-colors duration-1000 text-text-secondary">
              {t('APP.TAGLINE')}
            </p>
          </Card.Header>

          <Card.Body className="px-6 py-6">
            {/* Success Message */}
            {successMessage && (
              <motion.div
                initial={{ opacity: 0, y: -10 }}
                animate={{ opacity: 1, y: 0 }}
                className="mb-4 p-3 rounded-lg border transition-all duration-1000 bg-status-success-bg border-status-success-bg/50"
                role="status"
                aria-live="polite"
              >
                <p className="text-sm transition-colors duration-1000 text-status-success-text">
                  {successMessage}
                </p>
              </motion.div>
            )}

            {/* Error Message - Global form error */}
            {errorMessage && (
              <motion.div
                initial={{ opacity: 0, y: -10 }}
                animate={{ opacity: 1, y: 0 }}
                className="mb-4 p-3 rounded-lg border transition-all duration-1000 bg-status-error-bg border-status-error-bg/50"
                role="alert"
                aria-live="assertive"
              >
                <p className="text-sm transition-colors duration-1000 text-status-error-text">
                  {errorMessage}
                </p>
              </motion.div>
            )}

            {/* Credentials Form */}
            {formMode === 'credentials' && (
              <Form
                onSubmit={handleCredentialsSubmit}
                validationBehavior="aria"
                className="space-y-4"
              >
                <TextField
                  name="email"
                  type="email"
                  value={email}
                  onChange={setEmail}
                  isRequired
                  autoComplete="email"
                >
                  <Label>{t('LABELS.EMAIL')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <User className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input
                      placeholder={t('AUTH.USERNAME_OR_EMAIL_PLACEHOLDER')}
                      className={clsx('w-full pl-10')}
                    />
                  </div>
                </TextField>
                <TextField
                  name="password"
                  type="password"
                  value={password}
                  onChange={setPassword}
                  isRequired
                  autoComplete="current-password"
                >
                  <Label>{t('LABELS.PASSWORD')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <Lock className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input
                      placeholder={t('AUTH.PASSWORD_PLACEHOLDER')}
                      className={clsx('w-full pl-10')}
                    />
                  </div>
                </TextField>
                <div className="flex items-center justify-between">
                  <button
                    type="button"
                    onClick={() => {
                      setFormMode('forgot-password');
                      clearError();
                      setSuccessMessage(null);
                    }}
                    className="text-sm hover:underline transition-colors duration-300 text-right ml-auto block text-primary"
                  >
                    {t('AUTH.FORGOT_PASSWORD')}
                  </button>
                </div>
                <Button
                  type="submit"
                  className={clsx(
                    'w-full bg-gradient-to-r from-primary to-secondary text-text-on-primary font-semibold shadow-lg hover:shadow-primary/25 transition-all'
                  )}
                  isPending={isSubmitting}
                >
                  {isSubmitting ? <Spinner size="sm" color="current" /> : null}
                  {t('AUTH.SIGN_IN')}
                  {!isSubmitting ? <ArrowRight className="w-4 h-4" /> : null}
                </Button>
              </Form>
            )}

            {/* Enterprise SSO buttons — one per configured IdP,
                shown only on the credentials screen. Each routes to the Cognito
                Hosted UI with identity_provider=<name>. */}
            {formMode === 'credentials' && federatedIdps.length > 0 && (
              <div className="mt-6 space-y-3">
                <div className="flex items-center gap-3">
                  <Separator className="flex-1 bg-border" />
                  <span className="text-xs uppercase tracking-wide text-text-secondary">
                    {t('AUTH.SSO_DIVIDER')}
                  </span>
                  <Separator className="flex-1 bg-border" />
                </div>
                {federatedIdps.map((idp) => (
                  <Button
                    key={idp.name}
                    type="button"
                    variant="secondary"
                    className="w-full"
                    onPress={() => {
                      clearError();
                      saveOAuthRedirect(redirectParam);
                      void signInWithOAuth(idp.name);
                    }}
                  >
                    {t('AUTH.SIGN_IN_WITH', { provider: idp.label || idp.name })}
                  </Button>
                ))}
              </div>
            )}

            {/* MFA Form */}
            {formMode === 'mfa' && (
              <Form onSubmit={handleMfaSubmit} validationBehavior="aria" className="space-y-4">
                <p className="text-sm text-center mb-4 transition-colors duration-1000 text-text-secondary">
                  {t('AUTH.MFA_DESC')}
                </p>
                <TextField
                  name="mfaCode"
                  type="text"
                  value={mfaCode}
                  onChange={setMfaCode}
                  isRequired
                  autoComplete="one-time-code"
                >
                  <Label>{t('LABELS.VERIFICATION_CODE')}</Label>
                  <Input
                    placeholder={t('AUTH.MFA_CODE_PLACEHOLDER')}
                    maxLength={6}
                    inputMode="numeric"
                    pattern="[0-9]*"
                  />
                </TextField>
                <Button
                  type="submit"
                  className={clsx(
                    'w-full bg-gradient-to-r from-primary to-secondary text-text-on-primary font-semibold shadow-lg hover:shadow-primary/25 transition-all'
                  )}
                  isPending={isSubmitting}
                >
                  {isSubmitting ? <Spinner size="sm" color="current" /> : null}
                  {t('AUTH.VERIFY')}
                  {!isSubmitting ? <ArrowRight className="w-4 h-4" /> : null}
                </Button>
              </Form>
            )}

            {/* New Password Form */}
            {formMode === 'new-password' && (
              <Form
                onSubmit={handleNewPasswordSubmit}
                validationBehavior="aria"
                className="space-y-4"
              >
                <p className="text-sm text-center mb-4 transition-colors duration-1000 text-text-secondary">
                  {t('AUTH.NEW_PASSWORD_DESC')}
                </p>
                <TextField
                  name="newPassword"
                  type="password"
                  value={newPassword}
                  onChange={setNewPassword}
                  isRequired
                  autoComplete="new-password"
                >
                  <Label>{t('LABELS.NEW_PASSWORD')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <Lock className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input
                      placeholder={t('AUTH.NEW_PASSWORD_PLACEHOLDER')}
                      className={clsx('pl-10')}
                    />
                  </div>
                </TextField>
                <TextField
                  name="confirmPassword"
                  type="password"
                  value={confirmPassword}
                  onChange={setConfirmPassword}
                  isRequired
                  autoComplete="new-password"
                >
                  <Label>{t('LABELS.CONFIRM_PASSWORD')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <Lock className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input
                      placeholder={t('AUTH.CONFIRM_PASSWORD_PLACEHOLDER')}
                      className={clsx('pl-10')}
                    />
                  </div>
                </TextField>
                <Button
                  type="submit"
                  className={clsx(
                    'w-full bg-gradient-to-r from-primary to-secondary text-text-on-primary font-semibold shadow-lg hover:shadow-primary/25 transition-all'
                  )}
                  isPending={isSubmitting}
                >
                  {isSubmitting ? <Spinner size="sm" color="current" /> : null}
                  {t('AUTH.SET_PASSWORD')}
                  {!isSubmitting ? <ArrowRight className="w-4 h-4" /> : null}
                </Button>
              </Form>
            )}

            {/* Forgot Password Form */}
            {formMode === 'forgot-password' && (
              <Form
                onSubmit={handleForgotPasswordSubmit}
                validationBehavior="aria"
                className="space-y-4"
              >
                <p className="text-sm text-center mb-4 transition-colors duration-1000 text-text-secondary">
                  {t('AUTH.FORGOT_PASSWORD_DESC')}
                </p>
                <TextField
                  name="email"
                  type="email"
                  value={email}
                  onChange={setEmail}
                  isRequired
                  autoComplete="email"
                >
                  <Label>{t('LABELS.EMAIL')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <User className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input placeholder={t('AUTH.EMAIL_PLACEHOLDER')} className={clsx('pl-10')} />
                  </div>
                </TextField>
                <Button
                  type="submit"
                  className={clsx(
                    'w-full bg-gradient-to-r from-primary to-secondary text-text-on-primary font-semibold shadow-lg hover:shadow-primary/25 transition-all'
                  )}
                  isPending={isSubmitting}
                >
                  {isSubmitting ? <Spinner size="sm" color="current" /> : null}
                  {t('AUTH.SEND_RESET_CODE')}
                  {!isSubmitting ? <ArrowRight className="w-4 h-4" /> : null}
                </Button>
                <Separator className="my-4 transition-colors duration-1000 bg-border" />
                <div className="text-center">
                  <button
                    type="button"
                    onClick={() => {
                      setFormMode('credentials');
                      clearError();
                      setSuccessMessage(null);
                    }}
                    className="text-sm hover:underline transition-colors duration-300 text-primary"
                  >
                    {t('AUTH.BACK_TO_SIGN_IN')}
                  </button>
                </div>
              </Form>
            )}

            {/* Reset Code Form */}
            {formMode === 'reset-code' && (
              <Form
                onSubmit={handleResetCodeSubmit}
                validationBehavior="aria"
                className="space-y-4"
              >
                <p className="text-sm text-text-secondary">{t('AUTH.RESET_CODE_INSTRUCTIONS')}</p>
                <TextField
                  name="resetEmail"
                  type="email"
                  value={email}
                  onChange={setEmail}
                  isRequired
                  autoComplete="email"
                >
                  <Label>{t('LABELS.EMAIL')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <User className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input placeholder={t('AUTH.EMAIL_PLACEHOLDER')} className={clsx('pl-10')} />
                  </div>
                </TextField>
                <TextField
                  name="resetCode"
                  type="text"
                  value={resetCode}
                  onChange={setResetCode}
                  isRequired
                  autoComplete="one-time-code"
                >
                  <Label>{t('LABELS.RESET_CODE')}</Label>
                  <Input placeholder={t('AUTH.RESET_CODE_PLACEHOLDER')} />
                </TextField>
                <TextField
                  name="newPassword"
                  type="password"
                  value={newPassword}
                  onChange={setNewPassword}
                  isRequired
                  autoComplete="new-password"
                >
                  <Label>{t('LABELS.NEW_PASSWORD')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <Lock className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input
                      placeholder={t('AUTH.NEW_PASSWORD_PLACEHOLDER')}
                      className={clsx('pl-10')}
                    />
                  </div>
                </TextField>
                <TextField
                  name="confirmPassword"
                  type="password"
                  value={confirmPassword}
                  onChange={setConfirmPassword}
                  isRequired
                  autoComplete="new-password"
                >
                  <Label>{t('LABELS.CONFIRM_PASSWORD')}</Label>
                  <div className="relative">
                    <div className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                      <Lock className={iconClassName} aria-hidden="true" />
                    </div>
                    <Input
                      placeholder={t('AUTH.CONFIRM_PASSWORD_PLACEHOLDER')}
                      className={clsx('pl-10')}
                    />
                  </div>
                </TextField>
                <Button
                  type="submit"
                  className={clsx(
                    'w-full bg-gradient-to-r from-primary to-secondary text-text-on-primary font-semibold shadow-lg hover:shadow-primary/25 transition-all'
                  )}
                  isPending={isSubmitting}
                >
                  {isSubmitting ? <Spinner size="sm" color="current" /> : null}
                  {t('AUTH.RESET_PASSWORD')}
                  {!isSubmitting ? <ArrowRight className="w-4 h-4" /> : null}
                </Button>
                <Separator className="my-4 transition-colors duration-1000 bg-border" />
                <div className="text-center">
                  <button
                    type="button"
                    onClick={() => {
                      setFormMode('credentials');
                      clearError();
                      setSuccessMessage(null);
                    }}
                    className="text-sm hover:underline transition-colors duration-300 text-primary"
                  >
                    {t('AUTH.BACK_TO_SIGN_IN')}
                  </button>
                </div>
              </Form>
            )}
          </Card.Body>
        </Card>
      </motion.div>
    </div>
  );
}
