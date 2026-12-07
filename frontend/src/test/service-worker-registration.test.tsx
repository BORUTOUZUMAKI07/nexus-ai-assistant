import { render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const toastMock = vi.fn();
vi.mock("sonner", () => ({ toast: (...args: unknown[]) => toastMock(...args) }));

import { ServiceWorkerRegistration } from "@/components/pwa/ServiceWorkerRegistration";

describe("ServiceWorkerRegistration", () => {
  const originalServiceWorker = navigator.serviceWorker;

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
    Object.defineProperty(navigator, "serviceWorker", {
      value: originalServiceWorker,
      configurable: true,
    });
  });

  it("does not register outside production", async () => {
    vi.stubEnv("NODE_ENV", "test");
    const register = vi.fn();
    Object.defineProperty(navigator, "serviceWorker", {
      value: { register, addEventListener: vi.fn(), removeEventListener: vi.fn() },
      configurable: true,
    });

    render(<ServiceWorkerRegistration />);
    expect(register).not.toHaveBeenCalled();
  });

  it("registers the service worker in production", async () => {
    vi.stubEnv("NODE_ENV", "production");
    const register = vi.fn().mockResolvedValue({
      waiting: null,
      addEventListener: vi.fn(),
    });
    Object.defineProperty(navigator, "serviceWorker", {
      value: { register, addEventListener: vi.fn(), removeEventListener: vi.fn(), controller: null },
      configurable: true,
    });

    render(<ServiceWorkerRegistration />);
    await waitFor(() => {
      expect(register).toHaveBeenCalledWith("/sw.js", { scope: "/" });
    });
  });
});
