"use client";

import React, { useEffect, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import Image from "next/image";
import { useRouter } from "next/navigation";
import { ArrowRight, Eye, EyeOff, Loader2, Lock, LogIn, Mail, Shield, User } from "lucide-react";
import {
  registerUser,
  loginUser,
  verifyTwoFactor,
  startOAuthLogin,
  listOAuthProviders,
} from "@/lib/api";
import { checkAuth } from "@/lib/auth";

/**
 * Display name per provider. Falls back to capitalised provider name for
 * providers this UI doesn't know about yet — so a newly configured backend
 * provider still shows a button instead of being silently dropped.
 */
const PROVIDER_LABELS: Record<string, string> = Object.assign(Object.create(null), {
  google: "Google",
  github: "GitHub",
});

/** Fallback icon for providers this UI doesn't have a glyph for. */
function ProviderGlyphFallback() {
  return (
    <svg
      className="w-4 h-4"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={1.5}
        d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z"
      />
    </svg>
  );
}

/**
 * Provider glyph per provider, with a fallback for unknown providers.
 */
const PROVIDER_GLYPHS: Record<string, React.ReactNode> = Object.assign(Object.create(null), {
  google: <GoogleGlyph />,
  github: <GitHubGlyph />,
});

/**
 * The failure codes the OAuth callback redirects back with (`/signin?error=…`).
 *
 * The backend and the BFF callback proxy both send the user here on a failed
 * exchange; without this map (and the effect that reads it) the redirect lands
 * on an unexplained blank sign-in page. Unknown codes fall through to the
 * decoded value, which is the backend's own message.
 */
const OAUTH_ERROR_MESSAGES: Record<string, string> = {
  oauth_missing_params:
    "The sign-in response was missing required parameters. Please try again.",
  oauth_no_token: "We could not complete sign-in. Please try again.",
};

/**
 * Read `window.location.search` in a way that is safe to render.
 *
 * The server has no URL, so its snapshot is the empty string; React swaps in the
 * real value on the client without a hydration mismatch. This is the same
 * `useSyncExternalStore` primitive `CurrentYear` uses for the year, and it is
 * preferred here over a mount effect that calls `setState`, which
 * `react-hooks/set-state-in-effect` (correctly) rejects.
 */
const SUBSCRIBE = () => () => {};
const getServerSnapshot = () => "";
const getSnapshot = () => window.location.search;

/**
 * `?expired=1` means the page was reached by a session-expiry redirect rather
 * than by the user choosing to sign in. It deserves a calm explanation, not a
 * red error: nothing went wrong, the session simply ended.
 */
function isExpiredRedirect(search: string): boolean {
  return new URLSearchParams(search).get("expired") === "1";
}

/**
 * The message the OAuth callback redirected back with, or null.
 *
 * Pure, so it can be evaluated during render: `?oauth=2fa` means a TOTP-enabled
 * account must finish on the password form, and `?error=…` is a failed exchange
 * — either a known code or the backend's own (already percent-decoded) message,
 * which is surfaced verbatim so a new backend code still reaches the user.
 */
function resolveOAuthError(search: string): string | null {
  const params = new URLSearchParams(search);
  if (params.get("oauth") === "2fa") {
    return "Two-factor authentication is required. Sign in with your password to enter your code.";
  }
  const code = params.get("error");
  if (!code) return null;
  if (code.startsWith("oauth_callback_failed_")) {
    return "We could not complete sign-in with the provider. Please try again.";
  }
  return OAUTH_ERROR_MESSAGES[code] ?? code;
}

/**
 * Where to send the user after a successful sign-in.
 *
 * `?next=` is how a protected page — and the organization invite link — gets the
 * user back to what they were doing. Without it, every such link dead-ends at
 * `/app` and the invite token the user clicked is silently dropped.
 *
 * Only same-origin paths are honoured. A browser treats `//evil.com` and
 * `https://evil.com` as absolute, so passing either through would make this
 * login page an open redirect that an attacker can use to bounce freshly
 * authenticated users onto their own site. Backslashes are rejected too, since
 * WHATWG URL parsing normalises `\\evil.com` into a scheme-relative host.
 */
export function resolveNextPath(search: string): string {
  const raw = new URLSearchParams(search).get("next");
  if (!raw) return "/app";
  if (!raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) {
    return "/app";
  }
  return raw;
}

export default function SignInPage() {
  const router = useRouter();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [fullName, setFullName] = useState("");
  // A 2FA challenge is a half-finished login: the BFF holds the preauth token,
  // and this page only collects the second factor before navigating.
  const [awaitingTwoFactor, setAwaitingTwoFactor] = useState(false);
  const [twoFactorCode, setTwoFactorCode] = useState("");
  const [loading, setLoading] = useState(false);
  // `undefined` = no locally produced message yet, so fall back to whatever the
  // redirect URL carried. `null` = explicitly cleared by a retry. A string = a
  // message produced on this page (submit failure, OAuth start failure).
  const [error, setError] = useState<string | null | undefined>(undefined);
  const [retryAfter, setRetryAfter] = useState<number | null>(null);
  const [oauthProvider, setOAuthProvider] = useState<string | null>(null);
  // null means "not known yet", which is treated the same as "none": the OAuth
  // section stays hidden until the server has said what it supports. Rendering
  // the buttons optimistically and hiding them a moment later would be the
  // wrong direction to flicker.
  const [oauthProviders, setOAuthProviders] = useState<string[] | null>(null);

  // Read the redirect's query string without an effect (see `resolveOAuthError`).
  const searchString = useSyncExternalStore(SUBSCRIBE, getSnapshot, getServerSnapshot);
  const expired = isExpiredRedirect(searchString);
  const urlError = resolveOAuthError(searchString);
  // Same search string, one more question asked of it: where to land afterwards.
  const nextPath = resolveNextPath(searchString);
  // A message from the redirect URL is the initial one; a locally produced error
  // supersedes it for good.
  const errorMessage = error === undefined ? urlError : error;

  useEffect(() => {
    // Read the URL directly rather than the render snapshot: during hydration
    // the first commit can still carry the server's empty snapshot, and an
    // `?expired=1` visitor must never be bounced back into the workspace by a
    // stale access cookie before the form has even been shown.
    if (isExpiredRedirect(window.location.search)) return;
    // The access cookie is httpOnly, so session presence is verified against
    // the backend rather than by reading document.cookie.
    void checkAuth().then((authed) => {
      if (authed) router.replace(nextPath);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);

    try {
      if (mode === "register") {
        await registerUser({
          email,
          username: username || email.split("@")[0],
          password,
          full_name: fullName,
        });
      }
      if (awaitingTwoFactor) {
        // The hidden preauth cookie is exchanged for the real httpOnly session
        // cookies by /api/auth/2fa/verify -- page scripts never see either.
        await verifyTwoFactor(twoFactorCode.trim());
        router.replace(nextPath);
        return;
      }

      const result = await loginUser({ email, password });
      if (result.status === "2fa_required") {
        setAwaitingTwoFactor(true);
        setTwoFactorCode("");
        return;
      }
      // A normal login has already written the httpOnly session cookies; this
      // page only navigates once the server confirms the session was created.
      router.replace(nextPath);
    } catch (err) {
      if (err instanceof Error && "retryAfter" in err && err.retryAfter) {
        setRetryAfter((err as { retryAfter?: number }).retryAfter ?? null);
        setError(null);
      } else {
        setRetryAfter(null);
        setError(err instanceof Error ? err.message : "Authentication failed. Please check your credentials.");
      }
    } finally {
      setLoading(false);
    }
  };

  // The list of OAuth providers is server-side configuration, not a build-time
  // constant, so it is fetched rather than assumed. `listOAuthProviders` resolves
  // to [] on any failure, which lands here as "this deployment offers no OAuth"
  // and hides the section instead of offering a button that would 404. It also
  // retries a transient failure, because opening this page during the backend's
  // cold start used to hide OAuth with no reason and no second attempt. The
  // controller cancels the request *and* any pending backoff sleep on unmount, so
  // a page that is gone stops probing.
  useEffect(() => {
    const controller = new AbortController();
    void listOAuthProviders({ signal: controller.signal }).then((providers) => {
      if (controller.signal.aborted) return;
      if (!Array.isArray(providers)) {
        setOAuthProviders([]);
        return;
      }
      const usable = providers
        .filter((p) => p.configured)
        // Every configured provider gets a button: known ones use their glyph
        // and label, unknown ones get a generic fallback so a newly configured
        // backend provider is never silently dropped.
        .map((p) => p.name);
      setOAuthProviders(usable);
    });
    return () => controller.abort();
  }, []);

  const handleOAuth = async (provider: string) => {
    setError(null);
    setOAuthProvider(provider);
    try {
      const { authorization_url } = await startOAuthLogin(provider);
      // Send the whole tab to the IdP; the provider redirects back to
      // /api/auth/oauth/{provider}/callback where the httpOnly session is written.
      window.location.assign(authorization_url);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Single sign-on is unavailable.",
      );
      setOAuthProvider(null);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-main)] px-4">
      <div className="w-full max-w-md">
        <div className="mb-8 flex flex-col items-center text-center">
          <Link href="/" className="flex items-center justify-center">
            <Image src="/nexus-logo.svg" alt="Nexus" width={56} height={56} className="h-14 w-14 rounded-xl shadow-sm" />
          </Link>
          <h1 className="mt-5 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            {mode === "login" ? "Welcome back" : "Create your account"}
          </h1>
          <p className="mt-1.5 text-sm text-[var(--text-muted)]">
            {mode === "login"
              ? "Sign in to access your Nexus assistant"
              : "Join Nexus for production AI workflows"}
          </p>
        </div>

        {expired && (
          <div
            role="status"
            aria-live="polite"
            className="mb-4 flex items-start gap-2.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--accent-soft)] p-3 text-xs leading-relaxed text-[var(--text-secondary)]"
          >
            <LogIn
              className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent-ink)]"
              aria-hidden="true"
            />
            <p>
              You&apos;ve been signed out. Sign in again to pick up where you
              left off.
            </p>
          </div>
        )}

        {errorMessage && (
          <div
            role="alert"
            aria-live="assertive"
            className="mb-4 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-main)] p-3 text-xs text-[var(--status-danger)]"
          >
            {retryAfter !== null && retryAfter > 0 ? (
              <>
                Too many attempts. Try again in {retryAfter}s.
                <button
                  onClick={() => setRetryAfter(null)}
                  className="ml-2 text-[var(--accent-ink)] underline underline-offset-4 hover:text-[var(--accent)]"
                >
                  Dismiss
                </button>
              </>
            ) : (
              errorMessage
            )}
          </div>
        )}

        {/* OAuth is offered before the password form: a returning user whose
            session just ended is most likely to have signed in with a provider.
            The skeleton reserves the space while the configured-provider lookup
            is in flight, which on a free-tier cold start is the whole backend
            boot — a card that pops buttons in seconds later looks broken. */}
        {oauthProviders === null && (
          <div className="mb-4" role="status">
            <span className="sr-only">Loading sign-in options</span>
            {/* Bars only, no words — the "or continue with email" divider would
                promise a section that may turn out not to exist. */}
            <div aria-hidden="true" className="mb-4 flex justify-center">
              <div className="h-4 w-32 animate-pulse rounded bg-[var(--border-subtle)]" />
            </div>
            <div aria-hidden="true" className="grid gap-2">
              <div aria-hidden="true" className="h-[42px] animate-pulse rounded-lg bg-[var(--bg-surface-tint)]" />
              <div aria-hidden="true" className="h-[42px] animate-pulse rounded-lg bg-[var(--bg-surface-tint)]" />
            </div>
          </div>
        )}

        {oauthProviders !== null && oauthProviders.length > 0 && (
          <div className="mb-4">
            <div className="grid gap-2">
              {oauthProviders.map((provider) => (
                <button
                  key={provider}
                  type="button"
                  onClick={() => handleOAuth(provider)}
                  disabled={oauthProvider !== null}
                  className="flex w-full items-center justify-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-2.5 text-sm font-medium text-[var(--text-secondary)] shadow-sm transition-all hover:border-[var(--accent)] hover:text-[var(--accent-ink)] disabled:opacity-50"
                >
                  {oauthProvider === provider ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    PROVIDER_GLYPHS[provider] ?? <ProviderGlyphFallback />
                  )}
                  {oauthProvider === provider
                    ? "Redirecting…"
                    : `Continue with ${PROVIDER_LABELS[provider] ?? provider.charAt(0).toUpperCase() + provider.slice(1)}`}
                </button>
              ))}
            </div>
            <div className="mt-4 flex items-center gap-3 text-xs text-[var(--text-faint)]">
              <span className="h-px flex-1 bg-[var(--border-subtle)]" />
              or continue with email
              <span className="h-px flex-1 bg-[var(--border-subtle)]" />
            </div>
          </div>
        )}

        <form
          onSubmit={handleSubmit}
          className="space-y-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 shadow-float"
        >
          {mode === "register" && (
            <>
              <div>
                <label htmlFor="signin-full-name" className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]">Full Name</label>
                <div className="relative">
                  <User className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
                  <input
                    id="signin-full-name"
                    type="text"
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="Jane Doe"
                    className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] py-2 pl-9 pr-4 text-sm text-[var(--text-primary)] placeholder-[var(--text-faint)] focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
                  />
                </div>
              </div>
              <div>
                <label htmlFor="signin-username" className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]">Username</label>
                <div className="relative">
                  <User className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
                  <input
                    id="signin-username"
                    type="text"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="janedoe"
                    className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] py-2 pl-9 pr-4 text-sm text-[var(--text-primary)] placeholder-[var(--text-faint)] focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
                  />
                </div>
              </div>
            </>
          )}

          <div>
            <label htmlFor="signin-email" className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]">Email address</label>
            <div className="relative">
              <Mail className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
              <input
                id="signin-email"
                type="email"
                required
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="name@example.com"
                className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] py-2 pl-9 pr-4 text-sm text-[var(--text-primary)] placeholder-[var(--text-faint)] focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
              />
            </div>
          </div>

          <div>
            <label htmlFor="signin-password" className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]">Password</label>
            <div className="relative">
              <Lock className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
              <input
                id="signin-password"
                type={showPassword ? "text" : "password"}
                required
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••"
                className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] py-2 pl-9 pr-10 text-sm text-[var(--text-primary)] placeholder-[var(--text-faint)] focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
              />
              <button
                type="button"
                aria-label={showPassword ? "Hide password" : "Show password"}
                aria-controls="signin-password"
                aria-pressed={showPassword}
                onClick={() => setShowPassword((visible) => !visible)}
                className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1 text-[var(--text-faint)] transition-colors hover:text-[var(--text-secondary)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
              >
                {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>

          {mode === "login" && !awaitingTwoFactor && (
            <div className="text-right">
              <Link
                href="/forgot-password"
                className="text-xs font-medium text-[var(--accent-ink)] hover:underline"
              >
                Forgot password?
              </Link>
            </div>
          )}

          {awaitingTwoFactor && (
            <div>
              <label htmlFor="signin-two-factor-code" className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]">
                Authentication code
              </label>
              <div className="relative">
                <Shield className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
                <input
                  id="signin-two-factor-code"
                  type="text"
                  required
                  autoComplete="one-time-code"
                  inputMode="numeric"
                  maxLength={10}
                  value={twoFactorCode}
                  onChange={(e) => setTwoFactorCode(e.target.value)}
                  placeholder="000000"
                  className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] py-2 pl-9 pr-4 text-sm tracking-[0.3em] text-[var(--text-primary)] placeholder-[var(--text-faint)] focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
                />
              </div>
              <p className="mt-1.5 text-xs text-[var(--text-muted)]">
                Enter the code from your authenticator app to finish signing in.
              </p>
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="mt-2 flex w-full items-center justify-center gap-2 rounded-lg bg-[var(--accent)] px-4 py-2.5 text-sm font-semibold text-[var(--accent-foreground)] shadow-sm transition-all hover:bg-[var(--accent-hover)] disabled:opacity-50"
          >
            {loading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <>
                {awaitingTwoFactor
                  ? "Verify code"
                  : mode === "login"
                    ? "Sign In"
                    : "Get Started"}
                <ArrowRight className="h-4 w-4" />
              </>
            )}
          </button>
        </form>

        <div className="mt-5 text-center text-sm text-[var(--text-muted)]">
          {mode === "login" ? (
            <span>
              Don&apos;t have an account?{" "}
              <button
                type="button"
                onClick={() => {
                  setAwaitingTwoFactor(false);
                  setTwoFactorCode("");
                  setMode("register");
                }}
                className="font-medium text-[var(--accent-ink)] hover:text-[var(--accent-ink)] hover:underline"
              >
                Sign up
              </button>
            </span>
          ) : (
            <span>
              Already have an account?{" "}
              <button
                type="button"
                onClick={() => {
                  setAwaitingTwoFactor(false);
                  setTwoFactorCode("");
                  setMode("login");
                }}
                className="font-medium text-[var(--accent-ink)] hover:text-[var(--accent-ink)] hover:underline"
              >
                Sign in
              </button>
            </span>
          )}
        </div>

        <div className="mt-6 text-center">
          <Link
            href="/"
            className="inline-flex items-center gap-1.5 text-xs text-[var(--text-faint)] transition-colors hover:text-[var(--text-secondary)]"
          >
            <ArrowRight className="h-3.5 w-3.5 rotate-180" />
            Back to home
          </Link>
        </div>
      </div>
    </div>
  );
}

/**
 * Google's mark drawn monochrome: the standard 4-segment path data, one
 * `currentColor` fill for every segment. `docs/frontend-design.md` §3/§4.1 bans
 * hex literals in components, so the brand palette is not inlined here — the
 * glyph inherits the token color instead, which keeps it legible in Paper and
 * Void and consistent with `GitHubGlyph`.
 */
function GoogleGlyph() {
  return (
    <svg
      className="h-4 w-4"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
    >
      <path
        d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z"
      />
      <path
        d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"
      />
      <path
        d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"
      />
      <path
        d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"
      />
    </svg>
  );
}

function GitHubGlyph() {
  return (
    <svg className="h-4 w-4" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M12 .5C5.65.5.5 5.65.5 12c0 5.08 3.29 9.39 7.86 10.91.58.11.79-.25.79-.55 0-.27-.01-1.17-.02-2.12-3.2.7-3.87-1.36-3.87-1.36-.52-1.33-1.28-1.68-1.28-1.68-1.04-.71.08-.7.08-.7 1.15.08 1.76 1.19 1.76 1.19 1.03 1.75 2.69 1.25 3.35.95.1-.74.4-1.25.72-1.54-2.55-.29-5.24-1.28-5.24-5.69 0-1.26.45-2.28 1.19-3.09-.12-.29-.52-1.46.11-3.05 0 0 .97-.31 3.17 1.18a11.05 11.05 0 0 1 5.78 0c2.2-1.49 3.17-1.18 3.17-1.18.63 1.59.23 2.76.11 3.05.74.81 1.19 1.83 1.19 3.09 0 4.42-2.7 5.39-5.26 5.68.41.35.77 1.05.77 2.12 0 1.53-.01 2.76-.01 3.14 0 .3.2.66.8.55A11.52 11.52 0 0 0 23.5 12C23.5 5.65 18.35.5 12 .5z" />
    </svg>
  );
}
