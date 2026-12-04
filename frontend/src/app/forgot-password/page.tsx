"use client";

/**
 * Request a password-reset email.
 *
 * The backend answers with the same envelope for known and unknown addresses
 * (see `initiate_password_reset`), so this page must never say "no account with
 * that email" or otherwise reveal whether the address is registered. The
 * confirmation below is deliberately conditional: it is true in both cases.
 */
import React, { useState } from "react";
import Link from "next/link";
import Image from "next/image";
import { AlertCircle, ArrowRight, CheckCircle2, Loader2, Mail } from "lucide-react";
import { requestPasswordReset } from "@/lib/api";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [loading, setLoading] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await requestPasswordReset(email.trim());
      setSent(true);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Could not send the password reset email. Please try again.",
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
            Reset your password
          </h1>
          <p className="mt-1.5 text-sm text-[var(--text-muted)]">
            Enter the email address for your account and we&apos;ll send you a
            reset link.
          </p>
        </div>

        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 shadow-float">
          {error && (
            <div
              role="alert"
              aria-live="assertive"
              className="mb-4 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-main)] p-3 text-xs text-[var(--status-danger)]"
            >
              {error}
            </div>
          )}

          {sent ? (
            <div className="space-y-4">
              <p className="flex items-start gap-2 text-sm text-[var(--text-primary)]">
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-[var(--status-success)]" />
                <span>
                  If an account exists for that email, we&apos;ve sent a link to
                  reset your password. Check your inbox and spam folder.
                </span>
              </p>
              <Link
                href="/signin"
                className="flex w-full items-center justify-center rounded-lg bg-[var(--text-primary)] px-4 py-2.5 text-sm font-medium text-[var(--bg-main)]"
              >
                Back to sign in
              </Link>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label
                  htmlFor="forgot-email"
                  className="mb-1.5 block text-xs font-medium text-[var(--text-secondary)]"
                >
                  Email address
                </label>
                <div className="relative">
                  <Mail className="absolute left-3 top-2.5 h-4 w-4 text-[var(--text-faint)]" />
                  <input
                    id="forgot-email"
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

              <button
                type="submit"
                disabled={loading}
                className="mt-2 flex w-full items-center justify-center gap-2 rounded-lg bg-[var(--accent)] px-4 py-2.5 text-sm font-semibold text-[var(--accent-foreground)] shadow-sm transition-all hover:bg-[var(--accent-hover)] disabled:opacity-50"
              >
                {loading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <>
                    Send reset link
                    <ArrowRight className="h-4 w-4" />
                  </>
                )}
              </button>
            </form>
          )}
        </div>

        {!sent && (
          <div className="mt-5 text-center text-sm text-[var(--text-muted)]">
            Remembered it?{" "}
            <Link
              href="/signin"
              className="font-medium text-[var(--accent-ink)] hover:underline"
            >
              Back to sign in
            </Link>
          </div>
        )}

        {sent && (
          <div className="mt-6 flex items-start justify-center gap-1.5 text-center text-xs text-[var(--text-faint)]">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>Didn&apos;t get the email? Check spam, or try again in a few minutes.</span>
          </div>
        )}
      </div>
    </div>
  );
}
