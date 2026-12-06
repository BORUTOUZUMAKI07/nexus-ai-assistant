"use client";

import * as React from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";

/**
 * In-app replacement for `window.confirm`.
 *
 * The native prompt is blocking, cannot be styled, is not announced the same
 * way on every platform, and on some mobile browsers can be suppressed
 * entirely — so a destructive action could fire without any confirmation at
 * all. This provider renders a real Radix dialog with a focus trap, an
 * accessible title/description, Escape-to-cancel, and an explicit
 * confirm/cancel pair.
 *
 * Usage:
 *
 *   const confirm = useConfirm();
 *   if (!(await confirm({ title: "Delete project?", destructive: true }))) return;
 *
 * The promise resolves `true` only when the user activates the confirm button.
 * Closing the dialog (overlay, Escape, Cancel) resolves `false`, which is the
 * same safe default as a cancelled native prompt.
 */
export interface ConfirmOptions {
  /** Short question shown as the dialog heading. */
  title: string;
  /** Optional supporting sentence explaining the consequence. */
  description?: string;
  /** Confirm button text. Defaults to "Confirm". */
  confirmLabel?: string;
  /** Cancel button text. Defaults to "Cancel". */
  cancelLabel?: string;
  /**
   * Style the confirm button as destructive. Use this for actions that remove
   * or revoke data; it changes colour only, never behaviour.
   */
  destructive?: boolean;
}

export type ConfirmFn = (options: ConfirmOptions) => Promise<boolean>;

const ConfirmContext = React.createContext<ConfirmFn | null>(null);

interface PendingConfirm {
  options: ConfirmOptions;
  resolve: (confirmed: boolean) => void;
}

export function ConfirmProvider({ children }: { children: React.ReactNode }) {
  // The pending request holds on to its own resolver, so a second call while
  // one dialog is open replaces the first cleanly instead of stacking portals.
  const [pending, setPending] = React.useState<PendingConfirm | null>(null);
  // The ref mirrors the state for the callbacks: settling a promise is a side
  // effect and must not happen inside a state updater, which React can run
  // twice in StrictMode.
  const pendingRef = React.useRef<PendingConfirm | null>(null);

  const confirm = React.useCallback<ConfirmFn>(
    (options) =>
      new Promise<boolean>((resolve) => {
        // A superseded prompt can never be answered, so settle it as cancelled.
        pendingRef.current?.resolve(false);
        const next = { options, resolve };
        pendingRef.current = next;
        setPending(next);
      }),
    [],
  );

  const settle = React.useCallback((confirmed: boolean) => {
    const current = pendingRef.current;
    pendingRef.current = null;
    setPending(null);
    current?.resolve(confirmed);
  }, []);

  const options = pending?.options;

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Dialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) settle(false);
        }}
      >
        {/* A destructive prompt should start on the safe choice, not the one
            that deletes data. Radix focuses the first focusable element in DOM
            order, which is the Cancel button below. */}
        <DialogContent aria-modal="true">
          <DialogTitle className="text-base font-semibold text-[var(--text-primary)]">
            {options?.title ?? "Are you sure?"}
          </DialogTitle>
          {options?.description && (
            <DialogDescription className="mt-2 text-sm leading-relaxed text-[var(--text-muted)]">
              {options.description}
            </DialogDescription>
          )}
          <div className="mt-6 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button
              type="button"
              variant="outline"
              data-testid="confirm-cancel"
              onClick={() => settle(false)}
            >
              {options?.cancelLabel ?? "Cancel"}
            </Button>
            <Button
              type="button"
              variant={options?.destructive ? "destructive" : "default"}
              data-testid="confirm-action"
              onClick={() => settle(true)}
            >
              {options?.confirmLabel ?? "Confirm"}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </ConfirmContext.Provider>
  );
}

export function useConfirm(): ConfirmFn {
  const confirm = React.useContext(ConfirmContext);
  if (!confirm) {
    throw new Error("useConfirm must be used inside a ConfirmProvider");
  }
  return confirm;
}
