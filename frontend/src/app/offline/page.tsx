import type { Metadata } from "next";
import Link from "next/link";
import { NexusMark } from "@/components/shared/NexusMark";
import { WifiOff } from "lucide-react";
import { OfflineRetryButton } from "./retry-button";

export const metadata: Metadata = {
  title: "Offline - Nexus AI",
  robots: { index: false, follow: false },
};

export default function OfflinePage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-[var(--bg-main)] px-6 py-16">
      <div className="w-full max-w-md text-center">
        <div className="mx-auto mb-6 flex h-14 w-14 items-center justify-center rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
          <NexusMark className="h-7 w-7" />
        </div>
        <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-[var(--bg-surface)] text-[var(--text-muted)]">
          <WifiOff className="h-6 w-6" aria-hidden="true" />
        </div>
        <h1 className="text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
          You&apos;re offline
        </h1>
        <p className="mt-3 text-sm leading-relaxed text-[var(--text-muted)]">
          Nexus AI needs an internet connection to load your workspace and chat.
          Check your connection and try again.
        </p>
        <div className="mt-8 flex items-center justify-center gap-3">
          <OfflineRetryButton />
          <Link
            href="/"
            className="inline-flex items-center justify-center rounded-lg border border-[var(--border-subtle)] px-4 py-2.5 text-sm font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-surface)]"
          >
            Go to home
          </Link>
        </div>
      </div>
    </main>
  );
}
