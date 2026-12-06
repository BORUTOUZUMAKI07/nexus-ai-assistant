"use client";

import { Toaster } from "sonner";
import { useTheme } from "@/lib/theme";

/**
 * Toasts styled with the brand tokens so they follow light/dark automatically.
 *
 * A close button is always present: a toast that only disappears on a timer is
 * a problem for anyone who reads slowly or needs to copy its text, and it is the
 * only way to dismiss a sticky error. Status styling comes from the token
 * palette rather than Sonner's defaults, which do not know about Paper/Void.
 */
export function AppToaster() {
  const { resolved } = useTheme();
  return (
    <Toaster
      theme={resolved}
      position="bottom-right"
      closeButton
      visibleToasts={4}
      // Sonner applies this only below its 600px mobile breakpoint, lifting
      // toasts above the fixed composer instead of covering its controls.
      mobileOffset={{ bottom: 96 }}
      toastOptions={{
        style: {
          background: "var(--bg-surface-elevated)",
          color: "var(--text-primary)",
          border: "1px solid var(--border-subtle)",
          borderRadius: "10px",
          fontSize: "13px",
        },
        classNames: {
          title: "text-[var(--text-primary)]",
          description: "text-[var(--text-muted)]",
          actionButton:
            "bg-[var(--accent)] !text-[var(--accent-foreground)] font-semibold",
          cancelButton:
            "bg-[var(--bg-surface-tint)] !text-[var(--text-secondary)]",
          closeButton:
            "!bg-[var(--bg-surface-elevated)] !border-[var(--border-subtle)] !text-[var(--text-secondary)]",
        },
      }}
    />
  );
}
