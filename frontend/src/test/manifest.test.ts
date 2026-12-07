import { describe, expect, it } from "vitest";
import manifest from "@/app/manifest";

describe("PWA manifest", () => {
  it("defines an installable Nexus manifest", () => {
    const m = manifest();
    expect(m.name).toBe("Nexus AI");
    expect(m.short_name).toBe("Nexus");
    expect(m.start_url).toBe("/app");
    expect(m.scope).toBe("/");
    expect(m.display).toBe("standalone");
    expect(m.background_color).toBe("#fafaf9");
    expect(m.theme_color).toBe("#fafaf9");
    expect(m.icons?.map((i) => i.src)).toEqual([
      "/icons/icon-192x192.png",
      "/icons/icon-512x512.png",
      "/icons/maskable-192x192.png",
      "/icons/maskable-512x512.png",
    ]);
  });
});
