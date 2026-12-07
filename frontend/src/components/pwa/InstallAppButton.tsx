"use client";

import { Download } from "lucide-react";
import { useEffect, useState } from "react";

type BeforeInstallPromptEvent = Event & {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
};

const DISMISS_KEY = "nexus_pwa_install_dismissed";

function isStandalone(): boolean {
  if (typeof window === "undefined") return false;
  const byMedia =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(display-mode: standalone)").matches;
  const byNavigator = (window.navigator as Navigator & { standalone?: boolean }).standalone === true;
  return byMedia || byNavigator;
}

export function InstallAppButton({
  className = "",
  compact = false,
}: {
  className?: string;
  compact?: boolean;
}) {
  const [promptEvent, setPromptEvent] = useState<BeforeInstallPromptEvent | null>(null);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (isStandalone()) return;
    try {
      if (window.localStorage.getItem(DISMISS_KEY) === "1") return;
    } catch {
      // Ignore storage access errors and continue.
    }

    const onBeforeInstallPrompt = (event: Event) => {
      event.preventDefault();
      setPromptEvent(event as BeforeInstallPromptEvent);
      setVisible(true);
    };

    const onInstalled = () => {
      setVisible(false);
      setPromptEvent(null);
      try {
        window.localStorage.removeItem(DISMISS_KEY);
      } catch {
        // ignore
      }
    };

    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    window.addEventListener("appinstalled", onInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
      window.removeEventListener("appinstalled", onInstalled);
    };
  }, []);

  if (!visible || !promptEvent) return null;

  const onClick = async () => {
    try {
      await promptEvent.prompt();
      const choice = await promptEvent.userChoice;
      if (choice.outcome === "dismissed") {
        try {
          window.localStorage.setItem(DISMISS_KEY, "1");
        } catch {
          // ignore
        }
      }
    } finally {
      setVisible(false);
      setPromptEvent(null);
    }
  };

  return (
    <button
      type="button"
      onClick={onClick}
      className={className}
      title="Install Nexus app"
      aria-label="Install Nexus app"
    >
      <Download className={compact ? "h-4 w-4" : "h-3.5 w-3.5"} aria-hidden="true" />
      {!compact && <span>Install app</span>}
    </button>
  );
}
