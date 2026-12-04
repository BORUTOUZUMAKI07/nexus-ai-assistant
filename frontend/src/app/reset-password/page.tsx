"use client";

/**
 * Landing page for the token in a password-reset email.
 *
 * The backend mints `{APP_PUBLIC_URL}/reset-password?token=…`. The token is
 * single-use and is only spent by a successful reset, so a validation mistake
 * (too short, mismatch) can be corrected in place without requesting a new
 * email. No session is required.
 */
import React, { useState, useSyncExternalStore } from "react";
import Link from "next/link";
import Image from "next/image";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Eye,
  EyeOff,
  Loader2,
  Lock,
} from "lucide-react";
import { resetPassword } from "@/lib/api";

const SUBSCRIBE = () => () => {};
const getServerSnapshot = () => "";
const getSnapshot = () => window.location.search;
const getHydratedServerSnapshot = () => false;
const getHydratedSnapshot = () => true;

/** Mirrors the backend's `ResetPasswordRequest.new_password` min_length. */
const MIN_PASSWORD_LENGTH = 8;

export default function ResetPasswordPage() {
  const search = useSyncExternalStore(SUBSCRIBE, getSnapshot, getServerSnapshot);
  // Distinguish "the server rendered with no URL" from "the URL really has no
  // token". Without it a valid link would flash a missing-token alert while
  // hydrating, and a genuinely broken link would render a form that can never
  // submit.
  const hydrated = useSyncExternalStore(
    SUBSCRIBE,
    getHydratedSnapshot,
    getHydratedServerSnapshot,
  );
  const token = new URLSearchParams(search).get("token");
  const missingToken = hydrated && !token;

  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token) return;
    setError(null);
    if (password.length < MIN_PASSWORD_LENGTH) {
      setError(`Password must be at least ${MIN_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }
    setLoading(true);
    try {
      await resetPassword({ token, new_password: password });
      setDone(true);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Could not reset your password. Request a new reset link and try again.",
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-main)] px-4">
      <div className="w-full max-w-md">
        <div className="mb-8 flex flex-col items-center text-center">
          <Link href="/" className="flex items-center justify-center">
            <Image
              src="/nexus-logo.svg"
              alt="Nexus"
              width={56}
              height={56}
              className="h-14 w-14 rounded-xl shadow-sm"
            />
          </Link>
          <h1 className="mt-5 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            Choose a new password
          </h1>
        </div>

        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 shadow-float">
          {!hydrated && (
            <p className="flex items-center gap-2 text-sm text-[var(--text-muted)]">
              <Loader2 className="h-4 w-4 animate-spin" />
              Checking your reset link…
            </p>
          )}

          {hydrated && done && (
            <div className="space-y-4">
              <p className="flex items-start gap-2 text-sm text-[var(--text-primary)]">
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-[var(--status-success)]" />
                <span>Password updated. Sign in with your new password.</span>
              </p>
              <Link
                href="/signin"
                className="flex w-full items-center justify-center rounded-lg bg-[var(--text-primary)] px-4 py-2.5 text-sm font-medium text-[var(--bg-main)]"
              >
                Sign in
              </Link>
            </div>
          )}

          {hydrated && !done && missingToken && (
            <div role="alert" className="space-y-4">
              <p className="flex items-start gap-2 text-sm text-[var(--text-primary)]">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--status-danger)]" />
                <span>
                  This reset link is missing its token. Request a new password
                  reset email.
                </span>
              </p>
              <Link
                href="/forgot-password"
                className="flex w-full items-center justify-center rounded-lg border border-[var(--border-subtle)] px-4 py-2.5 text-sm font-medium text-[var(--text-secondary)]"
              >
                Request a new reset link
              </Link>
            </div>
          )}

          {hydrated && !done && !missingToken && (
            <form onSubmit={handleSubmit} className="space-y-4">
              {error && (
                <div
                  role="alert"
                  aria-live="assertive"
                  className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-main)] p-3 text-xs text-[var(--status-danger)]"
                >
                  {error}
                </div>
              )}

              <div>
                <label
                  htmlFor="reset-password"
                  className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]"
                >
                  New password
                </label>
                <div className="relative">
                  <Lock className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
                  <input
                    id="reset-password"
                    type={showPassword ? "text" : "password"}
                    required
                    minLength={MIN_PASSWORD_LENGTH}
                    autoComplete="new-password"
                    aria-describedby="reset-password-hint"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••"
                    className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] py-2 pl-9 pr-10 text-sm text-[var(--text-primary)] placeholder-[var(--text-faint)] focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
                  />
                  <button
                    type="button"
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    aria-controls="reset-password reset-password-confirm"
                    aria-pressed={showPassword}
                    onClick={() => setShowPassword((visible) => !visible)}
                    className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1 text-[var(--text-faint)] transition-colors hover:text-[var(--text-secondary)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
                  >
                    {showPassword ? (
                      <EyeOff className="h-4 w-4" />
                    ) : (
                      <Eye className="h-4 w-4" />
                    )}
                  </button>
                </div>
                <p
                  id="reset-password-hint"
                  className="mt-1.5 text-xs text-[var(--text-muted)]"
                >
                  Use at least {MIN_PASSWORD_LENGTH} characters.
                </p>
              </div>

              <div>
                <label
                  htmlFor="reset-password-confirm"
                  className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]"
                >
                  Confirm password
                </label>
                <div className="relative">
                  <Lock className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
                  <input
                    id="reset-password-confirm"
                    type={showPassword ? "text" : "password"}
                    required
                    minLength={MIN_PASSWORD_LENGTH}
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    placeholder="••••••••"
                    className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-main)] py-2 pl-9 pr-4 text-sm text-[var(--text-primary)] placeholder-[var(--text-faint)] focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
                  />
                </div>
              </div>

              <button
                type="submit"
                disabled={loading}
                className="mt-2 flex w-full items-center justify-center gap-2 rounded-lg bg-[var(--accent)] px-4 py-2.5 text-sm font-semibold text-[var(--accent-foreground)] shadow-sm transition-all hover:bg-[var(--accent-hover)] disabled:opacity-50"
              >
                {loading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <>
                    Reset password
                    <ArrowRight className="h-4 w-4" />
                  </>
                )}
              </button>
            </form>
          )}
        </div>

        {hydrated && !done && (
          <div className="mt-5 text-center text-sm text-[var(--text-muted)]">
            <Link
              href="/signin"
              className="font-medium text-[var(--accent-ink)] hover:underline"
            >
              Back to sign in
            </Link>
          </div>
        )}
      </div>
    </div>
  );
}
