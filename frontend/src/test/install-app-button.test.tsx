import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { InstallAppButton } from "@/components/pwa/InstallAppButton";

describe("InstallAppButton", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders nothing when app is not installable", () => {
    const { container } = render(<InstallAppButton />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows and triggers the install prompt when available", async () => {
    const prompt = vi.fn().mockResolvedValue(undefined);
    const userChoice = Promise.resolve({ outcome: "accepted" as const, platform: "web" });
    const listeners: Record<string, (event: Event) => void> = {};
    vi.spyOn(window, "addEventListener").mockImplementation(((type: string, cb: EventListener) => {
      listeners[type] = cb as (event: Event) => void;
    }) as typeof window.addEventListener);
    vi.spyOn(window, "removeEventListener").mockImplementation((() => {}) as typeof window.removeEventListener);
    Object.defineProperty(window, "matchMedia", {
      value: vi.fn().mockReturnValue({ matches: false }),
      configurable: true,
    });

    render(<InstallAppButton />);
    const event = new Event("beforeinstallprompt") as Event & {
      prompt: () => Promise<void>;
      userChoice: Promise<{ outcome: "accepted"; platform: string }>;
    };
    event.preventDefault = vi.fn();
    event.prompt = prompt;
    event.userChoice = userChoice;
    listeners.beforeinstallprompt?.(event);

    const button = await screen.findByRole("button", { name: "Install Nexus app" });
    fireEvent.click(button);

    expect(event.preventDefault).toHaveBeenCalled();
    expect(prompt).toHaveBeenCalled();
  });
});
