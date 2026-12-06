import { describe, it, expect } from "vitest"
import { readFileSync } from "node:fs"
import { resolve } from "node:path"

const read = (relative: string) =>
  readFileSync(resolve(process.cwd(), "src", relative), "utf8")

describe("accessibility polish — styles and toaster configuration", () => {
  const css = read("app/globals.css")

  it("disables landing and reveal animations in one reduced-motion block", () => {
    const reduced = css.slice(css.indexOf("@media (prefers-reduced-motion: reduce)"))
    for (const selector of [
      ".reveal-up",
      ".landing-aurora",
      ".landing-shimmer",
      ".landing-marquee",
      ".animate-bounce",
    ]) {
      expect(reduced, selector).toContain(selector)
    }
    // The streaming reductions added by another agent must survive.
    expect(reduced).toContain(".streaming-cursor")
    expect(reduced).toContain(".stream-caret::after")
    expect(reduced).toContain(".stream-dot")
    // Disabled reveal-up animations must not leave the element transparent.
    expect(reduced).toMatch(/\.reveal-up\s*\{[^}]*opacity:\s*1/)
  })

  it("arms the hidden reveal state only through the observer's class", () => {
    const base = css.match(/\.sr\s*\{([^}]*)\}/)
    expect(base).not.toBeNull()
    expect(base?.[1]).toContain("opacity: 1")
    // Hidden content is scoped to the class ScrollReveal adds after setup.
    expect(css).toMatch(/html\.reveal-ready\s*\.sr\s*\{/)
    // The theme script always sets data-theme, so it must never hide content:
    // that coupling blanked the landing page when the reveal never ran.
    expect(css).not.toMatch(/html\[data-theme\]\s+\.sr\s*\{/)
    expect(css).not.toMatch(/html\.js\s+\.sr\s*\{/)
  })

  it("only adds reveal-ready after the observer is constructed (fail open)", () => {
    const source = read("components/shared/ScrollReveal.tsx")
    expect(source).toContain('typeof IntersectionObserver !== "function"')
    expect(source).toContain('classList.add("reveal-ready")')
    expect(source.indexOf('classList.add("reveal-ready")')).toBeGreaterThan(
      source.indexOf("new IntersectionObserver")
    )
  })

  it("snaps scroll-reveal hidden so every pass can animate in again", () => {
    const hidden = css.match(/html\.reveal-ready\s*\.sr\s*\{([^}]*)\}/)
    expect(hidden).not.toBeNull()
    expect(hidden?.[1]).not.toMatch(/transition\s*:/)

    const shown = css.match(/html\.reveal-ready\s*\.sr\.in-view\s*\{([^}]*)\}/)
    expect(shown).not.toBeNull()
    expect(shown?.[1]).toMatch(/transition\s*:/)
  })

  it("keeps gradient text readable in forced-colors mode", () => {
    expect(css).toMatch(
      /@media \(forced-colors: active\)\s*\{[\s\S]*?\.text-gradient[\s\S]*?-webkit-text-fill-color:\s*currentColor/
    )
  })

  it("lifts the toaster above the fixed mobile composer without changing desktop", () => {
    const source = read("components/ui/sonner.tsx")
    expect(source).toContain("mobileOffset")
    expect(source).toMatch(/mobileOffset=\{\{\s*bottom:\s*96\s*\}\}/)
    expect(source).toContain('position="bottom-right"')
    // A timed exit alone is not dismissible for slow readers or sticky errors.
    expect(source).toMatch(/position="bottom-right"\s+closeButton/)
  })
})
