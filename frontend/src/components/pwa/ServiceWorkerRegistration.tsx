"use client";

import { useEffect } from "react";
import { toast } from "sonner";

const SW_URL = "/sw.js";

function promptForUpdate(registration: ServiceWorkerRegistration) {
  const waiting = registration.waiting;
  if (!waiting) return;

  const id = "pwa-update";
  toast("Update available", {
    id,
    description: "A new version of Nexus is ready.",
    duration: Infinity,
    action: {
      label: "Reload",
      onClick: () => {
        waiting.postMessage({ type: "SKIP_WAITING" });
      },
    },
  });
}

export function ServiceWorkerRegistration() {
  useEffect(() => {
    if (process.env.NODE_ENV !== "production") return;
    if (!("serviceWorker" in navigator)) return;

    let refreshing = false;
    const onControllerChange = () => {
      if (refreshing) return;
      refreshing = true;
      window.location.reload();
    };

    navigator.serviceWorker.addEventListener("controllerchange", onControllerChange);

    const register = async () => {
      try {
        const registration = await navigator.serviceWorker.register(SW_URL, { scope: "/" });

        if (registration.waiting) {
          promptForUpdate(registration);
        }

        registration.addEventListener("updatefound", () => {
          const installing = registration.installing;
          if (!installing) return;
          installing.addEventListener("statechange", () => {
            if (installing.state === "installed" && navigator.serviceWorker.controller) {
              promptForUpdate(registration);
            }
          });
        });
      } catch {
        // Registration failure should not break the app.
      }
    };

    void register();

    return () => {
      navigator.serviceWorker?.removeEventListener("controllerchange", onControllerChange);
    };
  }, []);

  return null;
}
